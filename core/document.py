"""Document handling: convert to PDF, detect blank pages, compute price."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pymupdf  # PyMuPDF

PDF_EXT = {".pdf"}
IMAGE_EXT = {".jpg", ".jpeg", ".png"}
SUPPORTED_EXT = PDF_EXT | IMAGE_EXT

FIRST_PAGE_PRICE = 0.50
OTHER_PAGE_PRICE = 0.20


@dataclass
class PrintJob:
    original_path: Path
    source: str                 # "Gmail" | "WhatsApp" | "Folder"
    sender: str
    pdf_path: Path | None = None     # cleaned PDF that will be printed
    total_pages: int = 0
    blank_pages: list[int] = field(default_factory=list)  # 1-based
    status: str = "Waiting"
    received_at: str = field(default_factory=lambda: datetime.now().strftime("%H:%M:%S"))
    error: str = ""
    removed: bool = False       # taken out of its order by the operator

    @property
    def pages_to_print(self) -> int:
        return self.total_pages - len(self.blank_pages)

    @property
    def price(self) -> float:
        return compute_price(self.pages_to_print)


def compute_price(pages: int, first_page: float = FIRST_PAGE_PRICE,
                  other_page: float = OTHER_PAGE_PRICE) -> float:
    """0.50 EUR for the first page, 0.20 EUR for each following page."""
    if pages <= 0:
        return 0.0
    return round(first_page + (pages - 1) * other_page, 2)


def is_supported(filename: str) -> bool:
    return Path(filename).suffix.lower() in SUPPORTED_EXT


def is_blank_page(page: pymupdf.Page, ink_threshold: int = 210,
                  max_ink_ratio: float = 0.0001) -> bool:
    """Return True if the page has nothing worth printing.

    1. If the page contains real text, it is NOT blank (fast path).
    2. Otherwise (scans, photos, drawings) the page is rendered in
       grayscale at 100 dpi. A pixel darker than `ink_threshold` counts as
       ink; light grey scanner noise is ignored. If ink pixels are below
       `max_ink_ratio` of the page (0.01 %, about 90 pixels on A4), the
       page is considered blank. A single short word is enough to keep it.
    """
    if page.get_text("text").strip():
        return False
    pix = page.get_pixmap(dpi=100, colorspace=pymupdf.csGRAY, alpha=False)
    samples = pix.samples
    table = bytes(1 if b < ink_threshold else 0 for b in range(256))
    ink = samples.translate(table).count(1)
    return ink / len(samples) <= max_ink_ratio


def image_to_pdf(image_path: Path, out_path: Path) -> Path:
    """Put a JPEG/PNG on an A4 page, scaled to fit with margins."""
    a4 = pymupdf.paper_rect("a4")
    margin = 20
    doc = pymupdf.open()
    img = pymupdf.open(image_path)
    w, h = img[0].rect.width, img[0].rect.height
    img.close()
    # landscape images go on a landscape page
    page_rect = a4 if h >= w else pymupdf.Rect(0, 0, a4.height, a4.width)
    page = doc.new_page(width=page_rect.width, height=page_rect.height)
    target = pymupdf.Rect(margin, margin, page_rect.width - margin,
                          page_rect.height - margin)
    page.insert_image(target, filename=str(image_path), keep_proportion=True)
    doc.save(out_path)
    doc.close()
    return out_path


def prepare_job(job: PrintJob, work_dir: Path) -> PrintJob:
    """Convert to PDF, detect blank pages and write a cleaned PDF."""
    work_dir.mkdir(parents=True, exist_ok=True)
    src = job.original_path
    ext = src.suffix.lower()
    try:
        if ext in IMAGE_EXT:
            pdf_in = image_to_pdf(src, work_dir / f"{src.stem}_img.pdf")
        elif ext in PDF_EXT:
            pdf_in = src
        else:
            raise ValueError(f"Unsupported file type: {ext}")

        doc = pymupdf.open(pdf_in)
        if doc.needs_pass:
            raise ValueError("PDF is password protected")
        job.total_pages = doc.page_count
        job.blank_pages = [i + 1 for i, p in enumerate(doc) if is_blank_page(p)]

        keep = [i for i in range(doc.page_count) if (i + 1) not in job.blank_pages]
        cleaned = work_dir / f"{src.stem}_print.pdf"
        if keep:
            doc.select(keep)
            doc.save(cleaned)
            job.pdf_path = cleaned
        else:
            job.status = "Skipped"
            job.error = "All pages are blank"
        doc.close()
    except Exception as exc:  # noqa: BLE001 - shown to the operator in the GUI
        job.status = "Error"
        job.error = str(exc)
    return job


def safe_filename(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in "._- " else "_" for c in name)
    return keep.strip() or "file"


def unique_path(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    base, ext = os.path.splitext(safe_filename(name))
    path = folder / f"{base}{ext}"
    n = 1
    while path.exists():
        path = folder / f"{base}_{n}{ext}"
        n += 1
    return path
