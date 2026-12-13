"""Watch-folder source: any PDF/JPEG dropped into a folder gets queued.

Useful for: files saved by hand from WhatsApp Desktop, USB keys, Bluetooth,
or for testing the app without Gmail/WhatsApp.
"""
from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path
from typing import Callable

from core.document import is_supported, unique_path

OnFile = Callable[[Path, str, str], None]


class FolderSource(threading.Thread):
    def __init__(self, on_file: OnFile, watch_dir: Path, inbox_dir: Path,
                 poll_seconds: float = 2.0, log: Callable[[str], None] = print):
        super().__init__(daemon=True, name="folder")
        self.on_file = on_file
        self.watch_dir = watch_dir
        self.inbox_dir = inbox_dir
        self.poll_seconds = poll_seconds
        self.log = log
        self._stop = threading.Event()
        self._sizes: dict[Path, int] = {}

    def stop(self):
        self._stop.set()

    def run(self):
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        self.log(f"Folder: watching {self.watch_dir}")
        while not self._stop.is_set():
            for f in self.watch_dir.iterdir():
                if not f.is_file() or not is_supported(f.name):
                    continue
                size = f.stat().st_size
                # wait until the size is stable (file completely copied)
                if self._sizes.get(f) != size:
                    self._sizes[f] = size
                    continue
                self._sizes.pop(f, None)
                dest = unique_path(self.inbox_dir, f.name)
                shutil.move(str(f), dest)
                self.log(f"Folder: received {f.name}")
                self.on_file(dest, "Folder", "local")
            self._stop.wait(self.poll_seconds)
