"""Download the portable SumatraPDF into the project (no Windows install).

SumatraPDF is not a Python package, so pip / requirements.txt cannot install
it. The portable version is a single .exe: this script puts it in
tools/SumatraPDF/SumatraPDF.exe, where the app looks first. Nothing is
installed on Windows and nothing is added to the registry; delete the folder
to remove it.

Run (from the taxiprint folder, with the venv's Python):
    python tools/get_sumatra.py            # latest known version
    python tools/get_sumatra.py 3.6.1      # a specific version
"""
from __future__ import annotations

import io
import sys
import urllib.request
import zipfile
from pathlib import Path

VERSION = "3.6.1"
URL = "https://www.sumatrapdfreader.org/dl/rel/{v}/SumatraPDF-{v}-64.zip"
DEST = Path(__file__).resolve().parent / "SumatraPDF" / "SumatraPDF.exe"


def main() -> int:
    version = sys.argv[1] if len(sys.argv) > 1 else VERSION
    if DEST.exists() and "--force" not in sys.argv:
        print(f"Already there: {DEST}  (use --force to download again)")
        return 0
    url = URL.format(v=version)
    print(f"Downloading {url} ...")
    req = urllib.request.Request(url, headers={"User-Agent": "TaxiPrint-setup"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = resp.read()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        exes = [n for n in zf.namelist()
                if n.lower().endswith(".exe") and "/" not in n]
        if len(exes) != 1:
            print(f"Unexpected zip content: {zf.namelist()}")
            return 1
        DEST.parent.mkdir(parents=True, exist_ok=True)
        DEST.write_bytes(zf.read(exes[0]))
    print(f"OK: {DEST} ({DEST.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
