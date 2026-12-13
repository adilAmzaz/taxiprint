"""An order = all the files one client sent close together.

Files from the same source and sender are grouped while the order is still
waiting and the previous file arrived less than `group_minutes` ago. The
order is priced as one job and printed as one merged PDF.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pymupdf

from core.document import (FIRST_PAGE_PRICE, OTHER_PAGE_PRICE, PrintJob,
                           compute_price)
from core.layout import layout, to_grayscale
from core.printer import PrintOptions, parse_page_range

DEFAULT_PRICES = {
    "black_white": {"first_page": FIRST_PAGE_PRICE, "other_page": OTHER_PAGE_PRICE},
    "color": {"first_page": FIRST_PAGE_PRICE, "other_page": OTHER_PAGE_PRICE},
}


@dataclass
class Order:
    number: int
    source: str
    sender: str
    jobs: list[PrintJob] = field(default_factory=list)
    status: str = "Waiting"      # Waiting | Printing | Printed | Error | Rejected
    error: str = ""
    received_at: str = field(default_factory=lambda: datetime.now().strftime("%H:%M:%S"))
    last_added: float = field(default_factory=time.monotonic)
    options: PrintOptions = field(default_factory=PrintOptions)
    prices: dict = field(default_factory=lambda: DEFAULT_PRICES)

    # ------------------------------------------------------------ grouping
    def can_take(self, job: PrintJob, window_seconds: float) -> bool:
        return (self.status == "Waiting"
                and self.source == job.source and self.sender == job.sender
                and time.monotonic() - self.last_added <= window_seconds)

    def add(self, job: PrintJob):
        self.jobs.append(job)
        self.last_added = time.monotonic()

    # ------------------------------------------------------------- totals
    @property
    def printable_jobs(self) -> list[PrintJob]:
        """Files that will really be printed: ready and not removed."""
        return [j for j in self.jobs
                if not j.removed and j.status == "Waiting" and j.pdf_path]

    @property
    def pages_to_print(self) -> int:
        return sum(j.pages_to_print for j in self.printable_jobs)

    @property
    def total_pages(self) -> int:
        return sum(j.total_pages for j in self.printable_jobs)

    @property
    def range_error(self) -> str:
        try:
            parse_page_range(self.options.pages, self.pages_to_print)
            return ""
        except ValueError as exc:
            return str(exc)

    @property
    def selected_pages(self) -> list[int]:
        """0-based indexes, in the merged order, of the pages to print."""
        try:
            return parse_page_range(self.options.pages, self.pages_to_print)
        except ValueError:
            return []

    @property
    def sheets_pages(self) -> int:
        """Pages billed: selected pages x copies."""
        return len(self.selected_pages) * self.options.copies

    @property
    def blank_removed(self) -> int:
        return sum(len(j.blank_pages) for j in self.printable_jobs)

    @property
    def price(self) -> float:
        """One order = one job: first page price, then other page price, for
        every printed page (all copies), using the color or B&W rate."""
        rate = self.prices["color" if self.options.color else "black_white"]
        return compute_price(self.sheets_pages, rate["first_page"], rate["other_page"])

    @property
    def files_label(self) -> str:
        if len(self.jobs) == 1:
            return self.jobs[0].original_path.name
        removed = len(self.jobs) - len(self.printable_jobs)
        text = f"{len(self.jobs)} files"
        return text + (f" ({removed} not printed)" if removed else "")

    @property
    def can_print(self) -> bool:
        return (self.status in ("Waiting", "Error") and bool(self.printable_jobs)
                and bool(self.selected_pages))

    # ------------------------------------------------------------ printing
    def build_pdf(self, work_dir: Path) -> Path:
        """The exact file sent to the printer: the printable files merged in
        the order received, only the selected pages, laid out on the chosen
        paper / orientation / scale, and grayscale for black & white.
        The viewer shows pages built by the same functions."""
        work_dir.mkdir(parents=True, exist_ok=True)
        out = work_dir / f"order_{self.number:04d}_print.pdf"
        merged = pymupdf.open()
        for job in self.printable_jobs:
            with pymupdf.open(job.pdf_path) as doc:
                merged.insert_pdf(doc)
        final = layout(merged, self.options, self.selected_pages)
        if not self.options.color:
            final = to_grayscale(final)
        final.save(out, garbage=3, deflate=True)
        final.close()
        merged.close()
        return out
