"""Cross-platform silent PDF printing.

Linux  : CUPS `lp` command (installed on almost every distro).
Windows: SumatraPDF in silent mode (free, tiny, reliable). Falls back to
         the default PDF app via ShellExecute "print" if Sumatra is missing,
         but that may open a window and is less reliable.
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

IS_WINDOWS = platform.system() == "Windows"

# Project folder (next to the .exe when packaged with PyInstaller)
APP_DIR = (Path(sys.executable).parent if getattr(sys, "frozen", False)
           else Path(__file__).resolve().parents[1])
# Portable copy downloaded by tools/get_sumatra.py: checked first
LOCAL_SUMATRA = APP_DIR / "tools" / "SumatraPDF" / "SumatraPDF.exe"

SUMATRA_CANDIDATES = [
    str(LOCAL_SUMATRA),
    r"C:\Program Files\SumatraPDF\SumatraPDF.exe",
    r"C:\Program Files (x86)\SumatraPDF\SumatraPDF.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\SumatraPDF\SumatraPDF.exe"),
]


def list_printers() -> list[str]:
    if IS_WINDOWS:
        try:
            import win32print  # pywin32
            flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
            return [p[2] for p in win32print.EnumPrinters(flags)]
        except ImportError:
            return []
    if shutil.which("lpstat"):
        out = subprocess.run(["lpstat", "-a"], capture_output=True, text=True).stdout
        return [line.split()[0] for line in out.splitlines() if line.strip()]
    return []


def default_printer() -> str | None:
    if IS_WINDOWS:
        try:
            import win32print
            return win32print.GetDefaultPrinter()
        except ImportError:
            return None
    if shutil.which("lpstat"):
        out = subprocess.run(["lpstat", "-d"], capture_output=True, text=True).stdout
        if ":" in out:
            return out.split(":", 1)[1].strip() or None
    return None


def _find_sumatra(configured: str | None) -> str | None:
    if configured and not Path(configured).is_absolute():
        configured = str(APP_DIR / configured)      # relative to the project
    for path in [configured, *SUMATRA_CANDIDATES]:
        if path and Path(path).is_file():
            return path
    return shutil.which("SumatraPDF")


def find_sumatra(configured: str | None = None) -> str | None:
    """Path of SumatraPDF.exe, or None if it is not available."""
    return _find_sumatra(configured) if IS_WINDOWS else None


def print_pdf(pdf_path: Path, printer: str | None = None,
              sumatra_path: str | None = None,
              options: PrintOptions | None = None) -> None:
    """Send a PDF to the printer. Raises RuntimeError on failure.

    The page range is NOT applied here: Order.build_pdf already keeps only
    the selected pages, so the printer always gets exactly what is billed.
    """
    pdf_path = Path(pdf_path).resolve()
    opts = options or PrintOptions()
    if IS_WINDOWS:
        sumatra = _find_sumatra(sumatra_path)
        if sumatra:
            cmd = [sumatra, "-silent", "-exit-when-done"]
            cmd += ["-print-to", printer] if printer else ["-print-to-default"]
            cmd += ["-print-settings", opts.sumatra_settings(), str(pdf_path)]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if res.returncode != 0:
                raise RuntimeError(f"SumatraPDF failed: {res.stderr or res.returncode}")
            return
        if not opts.is_basic():
            raise RuntimeError(
                "print options need SumatraPDF (free): install it with "
                "'winget install SumatraPDF.SumatraPDF' or from sumatrapdfreader.org")
        # Fallback: default PDF reader, default printer only, no options
        os.startfile(str(pdf_path), "print")  # type: ignore[attr-defined]
        return

    if not shutil.which("lp"):
        raise RuntimeError("CUPS 'lp' command not found (sudo apt install cups-client)")
    cmd = ["lp", *opts.lp_args()]
    if printer:
        cmd += ["-d", printer]
    cmd.append(str(pdf_path))
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise RuntimeError(f"lp failed: {res.stderr.strip()}")


# ------------------------------------------------------------------ options
PAPERS = ["A4", "A3", "A5", "Letter", "Legal"]
DUPLEX = {"simplex": "One-sided", "long": "Two-sided (long edge)",
          "short": "Two-sided (short edge)"}
ORIENTATION = {"auto": "Automatic", "portrait": "Portrait", "landscape": "Landscape"}
SCALE = {"fit": "Fit to page", "noscale": "Actual size", "shrink": "Shrink if too big"}


@dataclass
class PrintOptions:
    copies: int = 1
    color: bool = True              # False = black & white
    paper: str = "A4"
    duplex: str = "simplex"         # simplex | long | short
    orientation: str = "auto"       # auto | portrait | landscape
    scale: str = "fit"              # fit | noscale | shrink
    pages: str = ""                 # "" = all pages, else e.g. "1-3, 5"

    @classmethod
    def from_dict(cls, data: dict | None) -> "PrintOptions":
        known = {f.name for f in fields(cls)}
        opts = cls(**{k: v for k, v in (data or {}).items() if k in known})
        opts.pages = ""             # a page range only makes sense per order
        return opts

    def as_dict(self) -> dict:
        d = asdict(self)
        d.pop("pages")
        return d

    def copy(self) -> "PrintOptions":
        return replace(self)

    def is_basic(self) -> bool:
        """True if the printer's own defaults are fine (no special option)."""
        return (self.copies == 1 and self.color and self.duplex == "simplex"
                and self.orientation == "auto" and self.paper == "A4")

    def summary(self) -> str:
        parts = [f"{self.copies} copies" if self.copies > 1 else "1 copy",
                 "Color" if self.color else "Black & white", self.paper,
                 DUPLEX[self.duplex]]
        if self.orientation != "auto":
            parts.append(ORIENTATION[self.orientation])
        if self.scale != "fit":
            parts.append(SCALE[self.scale])
        return " - ".join(parts)

    # Paper, orientation and scale are already applied to the PDF itself
    # (core/layout.py), so the printer only gets "fit" (stay inside the
    # printable margins), the paper to pick, color mode, sides and copies.
    def sumatra_settings(self) -> str:
        return ",".join([
            f"{self.copies}x", "color" if self.color else "monochrome",
            f"paper={self.paper}", "fit",
            {"simplex": "simplex", "long": "duplexlong", "short": "duplexshort"}[self.duplex]])

    def lp_args(self) -> list[str]:
        a = ["-n", str(self.copies), "-o", f"media={self.paper}",
             "-o", "print-color-mode=" + ("color" if self.color else "monochrome"),
             "-o", "sides=" + {"simplex": "one-sided", "long": "two-sided-long-edge",
                               "short": "two-sided-short-edge"}[self.duplex]]
        if not self.color:
            a += ["-o", "ColorModel=Gray"]
        return a + ["-o", "fit-to-page"]


def parse_page_range(text: str, total: int) -> list[int]:
    """'1-3, 5' -> [0, 1, 2, 4] (0-based). Empty text = all pages.
    Raises ValueError with a readable message on bad input."""
    text = text.replace(" ", "").replace(";", ",")
    if not text:
        return list(range(total))
    pages: list[int] = []
    for chunk in text.split(","):
        if not chunk:
            continue
        if "-" in chunk:
            a, _, b = chunk.partition("-")
            if not a.isdigit() or (b and not b.isdigit()):
                raise ValueError(f"'{chunk}' is not a page range")
            start, end = int(a), int(b) if b else total
        elif chunk.isdigit():
            start = end = int(chunk)
        else:
            raise ValueError(f"'{chunk}' is not a page number")
        if start < 1 or end > total or start > end:
            raise ValueError(f"pages must be between 1 and {total}")
        pages.extend(p - 1 for p in range(start, end + 1) if p - 1 not in pages)
    return pages
