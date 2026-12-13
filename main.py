"""TaxiPrint - receives PDF/JPEG from Gmail and WhatsApp and prints them.

Run:  python main.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from core.switches import DEFAULTS as SWITCH_DEFAULTS, Switches
from gui import MainWindow

# When packaged with PyInstaller, config files live next to the .exe
BASE = (Path(sys.executable).parent if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent)
CONFIG_FILE = BASE / "config.json"
DEFAULT_CONFIG = {
    "auto_print": False,
    "printer": "",
    "sumatra_path": "",
    "data_dir": "data",
    "group_minutes": 5,        # files from the same client within 5 min = one order
    "auto_print_delay": 15,    # auto mode: wait 15 s after the last file of an order
    "print_defaults": {"copies": 1, "color": True, "paper": "A4",
                       "duplex": "simplex", "orientation": "auto", "scale": "fit"},
    "prices": {"black_white": {"first_page": 0.50, "other_page": 0.20},
               "color": {"first_page": 0.50, "other_page": 0.20}},
    "receive": dict(SWITCH_DEFAULTS),   # checkboxes in the window
    "gmail": {"enabled": False, "poll_seconds": 20,
              "min_image_px": 300, "min_image_kb": 0},
    "whatsapp": {"enabled": False, "port": 8080, "access_token": "",
                 "verify_token": "change-me", "app_secret": ""},
    "watch_folder": {"enabled": True, "path": "data/drop_here"},
}


def load_config() -> dict:
    if not CONFIG_FILE.exists():
        CONFIG_FILE.write_text(json.dumps(DEFAULT_CONFIG, indent=2))
    cfg = {**DEFAULT_CONFIG, **json.loads(CONFIG_FILE.read_text())}
    return cfg


def save_config(cfg: dict):
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2))


def main():
    cfg = load_config()
    data = BASE / cfg["data_dir"]
    inbox, work = data / "inbox", data / "work"

    app = QApplication(sys.argv)
    switches = Switches(cfg.get("receive"))
    running = {"gmail": cfg["gmail"]["enabled"], "whatsapp": cfg["whatsapp"]["enabled"]}

    def on_switches_changed():
        cfg["receive"] = switches.as_dict()
        save_config(cfg)

    win = MainWindow(cfg, work, switches, running, on_switches_changed)
    sources = []

    if cfg["watch_folder"]["enabled"]:
        from sources.folder_source import FolderSource
        sources.append(FolderSource(win.submit_file, BASE / cfg["watch_folder"]["path"],
                                    inbox, log=win.log))
    if cfg["gmail"]["enabled"]:
        from sources.gmail_source import GmailSource
        g = cfg["gmail"]
        sources.append(GmailSource(win.submit_file, inbox, BASE,
                                   g.get("poll_seconds", 20), log=win.log,
                                   switches=switches,
                                   min_image_px=g.get("min_image_px", 300),
                                   min_image_kb=g.get("min_image_kb", 0)))
    if cfg["whatsapp"]["enabled"]:
        from sources.whatsapp_source import WhatsAppSource
        w = cfg["whatsapp"]
        sources.append(WhatsAppSource(win.submit_file, inbox, w["access_token"],
                                      w["verify_token"], w["app_secret"], w["port"],
                                      log=win.log, switches=switches))
    for s in sources:
        s.start()

    from core import printer
    if printer.IS_WINDOWS:
        sumatra = printer.find_sumatra(cfg.get("sumatra_path"))
        if sumatra:
            win.log(f"SumatraPDF: {sumatra}")
        else:
            win.log("SumatraPDF not found: print options (B&W, copies, two-sided...) "
                    "will not work. Run: python tools/get_sumatra.py")
    win.show()
    code = app.exec()
    for s in sources:
        s.stop()
    sys.exit(code)


if __name__ == "__main__":
    main()
