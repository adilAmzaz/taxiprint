"""Build the exact pages that will be printed, from the print options.

The same function feeds the preview and the printer, so what the operator
sees is what comes out:
  - paper size and orientation: each page is placed on a sheet of the
    chosen paper (A4, A3, ...), portrait or landscape;
  - scale: fit to page / actual size / shrink only if too big;
  - black & white: pages are converted to grayscale, so even a printer that
    ignores the "monochrome" setting cannot print (and spend) color.
"""
from __future__ import annotations

import pymupdf

PAPER_NAMES = {"A4": "a4", "A3": "a3", "A5": "a5", "Letter": "letter", "Legal": "legal"}
GRAY_DPI = 300          # resolution of black & white pages sent to the printer


def paper_rect(paper: str, landscape: bool) -> pymupdf.Rect:
    r = pymupdf.paper_rect(PAPER_NAMES.get(paper, "a4"))
    return pymupdf.Rect(0, 0, r.height, r.width) if landscape else r


def _placement(src: pymupdf.Rect, sheet: pymupdf.Rect, scale: str):
    """Return (target rect on the sheet, clip rect on the source or None)."""
    fit = min(sheet.width / src.width, sheet.height / src.height)
    if scale == "fit":
        zoom = fit
    elif scale == "shrink":
        zoom = min(1.0, fit)
    else:                                   # "noscale": actual size
        zoom = 1.0
    w, h = src.width * zoom, src.height * zoom
    clip = None
    if w > sheet.width or h > sheet.height:  # actual size bigger than the sheet:
        cw, ch = min(w, sheet.width), min(h, sheet.height)   # keep the centre
        cx, cy = src.width / 2, src.height / 2
        clip = pymupdf.Rect(cx - cw / 2, cy - ch / 2, cx + cw / 2, cy + ch / 2)
        w, h = cw, ch
    x = (sheet.width - w) / 2
    y = (sheet.height - h) / 2
    return pymupdf.Rect(x, y, x + w, y + h), clip


def layout(src: pymupdf.Document, options, pages: list[int] | None = None) -> pymupdf.Document:
    """New document: the chosen pages of `src` placed on sheets of the
    chosen paper, orientation and scale (colors untouched)."""
    if any(p.rotation for p in src):
        # show_pdf_page ignores /Rotate: bake the rotation into a copy first
        rotated, src = src, pymupdf.open()
        src.insert_pdf(rotated)
        for p in src:
            if p.rotation:
                p.remove_rotation()
    out = pymupdf.open()
    for pno in (range(src.page_count) if pages is None else pages):
        page = src[pno]
        rect = page.rect                     # as displayed (rotation applied)
        if options.orientation == "auto":
            landscape = rect.width > rect.height
        else:
            landscape = options.orientation == "landscape"
        sheet = paper_rect(options.paper, landscape)
        new = out.new_page(width=sheet.width, height=sheet.height)
        target, clip = _placement(rect, sheet, options.scale)
        new.show_pdf_page(target, src, pno, clip=clip)
    return out


def to_grayscale(doc: pymupdf.Document, dpi: int = GRAY_DPI) -> pymupdf.Document:
    """Grayscale copy of every page (rendered as an image at `dpi`)."""
    out = pymupdf.open()
    for page in doc:
        pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
        new = out.new_page(width=page.rect.width, height=page.rect.height)
        new.insert_image(new.rect, pixmap=pix)
    return out
