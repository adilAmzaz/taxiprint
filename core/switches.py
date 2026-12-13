"""On/off switches shown as checkboxes in the window.

Shared by the GUI (which changes them) and the sources (which read them),
so a click takes effect immediately, without restarting the app.
"""
from __future__ import annotations

from pathlib import Path

from core.document import IMAGE_EXT, PDF_EXT

DEFAULTS = {"gmail": True, "whatsapp": True, "pdf": True, "images": True}


class Switches:
    def __init__(self, values: dict | None = None):
        values = {**DEFAULTS, **(values or {})}
        self.gmail: bool = bool(values["gmail"])
        self.whatsapp: bool = bool(values["whatsapp"])
        self.pdf: bool = bool(values["pdf"])
        self.images: bool = bool(values["images"])

    def accepts(self, filename: str) -> bool:
        """True if this file type is currently allowed to be printed."""
        ext = Path(filename).suffix.lower()
        if ext in PDF_EXT:
            return self.pdf
        if ext in IMAGE_EXT:
            return self.images
        return False

    def as_dict(self) -> dict:
        return {"gmail": self.gmail, "whatsapp": self.whatsapp,
                "pdf": self.pdf, "images": self.images}
