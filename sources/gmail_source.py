"""Gmail source: polls the inbox with the official Gmail API.

Setup (once):
 1. https://console.cloud.google.com -> new project -> enable "Gmail API".
 2. OAuth consent screen (External, add your address as test user).
 3. Credentials -> Create OAuth client ID -> "Desktop app" -> download JSON
    and save it as credentials.json next to main.py.
 4. First run opens the browser to authorize; token.json is then saved.

Only messages received AFTER the app was started are processed: older
mail already in the inbox is ignored, even if unread. Each new message with
a PDF/JPEG/PNG attachment is downloaded, then gets the label "TaxiPrint/Done"
and is marked as read so it is never printed twice. Images embedded in the
email body (signature logos, social icons...) are skipped.

The Gmail / PDF / Images checkboxes in the window are read on every poll:
while Gmail is unchecked nothing is read, and mail received meanwhile is
NOT picked up when it is checked again.

Logo filtering (config.json -> "gmail"):
  "min_image_px": 300     images whose width OR height is below this are
                          treated as logos/icons and skipped
  "min_image_kb": 0       images smaller than this (in KB) are skipped (0 = off)
"""
from __future__ import annotations

import base64
import re
import threading
import time
from pathlib import Path
from typing import Callable

from core.document import IMAGE_EXT, is_supported, unique_path
from core.switches import Switches

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
DONE_LABEL = "TaxiPrint/Done"

OnFile = Callable[[Path, str, str], None]   # (path, source, sender)


class GmailSource(threading.Thread):
    def __init__(self, on_file: OnFile, inbox_dir: Path, base_dir: Path,
                 poll_seconds: int = 20, log: Callable[[str], None] = print,
                 switches: Switches | None = None, min_image_px: int = 300,
                 min_image_kb: int = 0):
        super().__init__(daemon=True, name="gmail")
        self.on_file = on_file
        self.inbox_dir = inbox_dir
        self.base_dir = base_dir
        self.poll_seconds = poll_seconds
        self.log = log
        self.switches = switches or Switches()
        self._was_on = self.switches.gmail
        self.min_image_px = min_image_px
        self.min_image_kb = min_image_kb
        self._stop = threading.Event()
        self.service = None
        self.label_id = None
        # Moment the app was opened: anything received before is ignored.
        self.start_ms = int(time.time() * 1000)

    def stop(self):
        self._stop.set()

    # ---------- auth ----------
    def _connect(self):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build

        token = self.base_dir / "token.json"
        secrets = self.base_dir / "credentials.json"
        creds = None
        if token.exists():
            creds = Credentials.from_authorized_user_file(str(token), SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not secrets.exists():
                    raise FileNotFoundError("credentials.json missing (see README)")
                flow = InstalledAppFlow.from_client_secrets_file(str(secrets), SCOPES)
                creds = flow.run_local_server(port=0)
            token.write_text(creds.to_json())
        self.service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        self.label_id = self._get_or_create_label()

    def _get_or_create_label(self) -> str:
        labels = self.service.users().labels().list(userId="me").execute()["labels"]
        for lab in labels:
            if lab["name"] == DONE_LABEL:
                return lab["id"]
        body = {"name": DONE_LABEL, "labelListVisibility": "labelShow",
                "messageListVisibility": "show"}
        return self.service.users().labels().create(userId="me", body=body).execute()["id"]

    # ---------- polling ----------
    def run(self):
        try:
            self._connect()
            self.log("Gmail: connected")
        except Exception as exc:  # noqa: BLE001
            self.log(f"Gmail: connection failed - {exc}")
            return
        while not self._stop.is_set():
            try:
                self._poll_once()
            except Exception as exc:  # noqa: BLE001
                self.log(f"Gmail: error - {exc}")
            self._stop.wait(self.poll_seconds)

    def _poll_once(self):
        if not self.switches.gmail:
            self._was_on = False
            return
        if not self._was_on:      # just re-enabled: ignore mail received while off
            self._was_on = True
            self.start_ms = int(time.time() * 1000)
            self.log("Gmail: enabled, waiting for new emails")
        # after: works at the second level (Gmail accepts epoch seconds);
        # the exact cut-off is re-checked with internalDate below.
        after = self.start_ms // 1000 - 60
        query = (f"after:{after} is:unread has:attachment "
                 f"-label:{DONE_LABEL.replace('/', '-')} "
                 "(filename:pdf OR filename:jpg OR filename:jpeg OR filename:png)")
        res = self.service.users().messages().list(userId="me", q=query,
                                                   maxResults=20).execute()
        for ref in res.get("messages", []):
            self._handle_message(ref["id"])

    def _handle_message(self, msg_id: str):
        users = self.service.users()
        msg = users.messages().get(userId="me", id=msg_id, format="full").execute()
        if int(msg.get("internalDate", 0)) < self.start_ms:
            return  # received before the app was opened: leave it alone
        headers = {h["name"].lower(): h["value"] for h in msg["payload"].get("headers", [])}
        sender = headers.get("from", "unknown")

        cids = _referenced_cids(msg["payload"])
        taken = 0

        for part in _walk_parts(msg["payload"]):
            filename = part.get("filename")
            if not filename or not is_supported(filename):
                continue
            is_image = Path(filename).suffix.lower() in IMAGE_EXT
            if not self.switches.accepts(filename):
                kind = "images" if is_image else "PDF"
                self.log(f"Gmail: ignored {filename} ({kind} disabled)")
                continue
            if is_image:
                if _is_embedded_image(part, cids):
                    continue  # logo / icon shown inside the email body
            body = part.get("body", {})
            if "attachmentId" in body:
                att = users.messages().attachments().get(
                    userId="me", messageId=msg_id, id=body["attachmentId"]).execute()
                data = att["data"]
            else:
                data = body.get("data", "")
            raw = base64.urlsafe_b64decode(data)
            if is_image:
                reason = self._too_small(raw)
                if reason:
                    self.log(f"Gmail: skipped {filename} ({reason}, probably a logo)")
                    continue
            path = unique_path(self.inbox_dir, filename)
            path.write_bytes(raw)
            self.log(f"Gmail: received {filename} from {sender}")
            self.on_file(path, "Gmail", sender)
            taken += 1

        # Labelled so it is not checked again. Marked as read only if something
        # was taken, so emails the app ignored stay visible as unread.
        body = {"addLabelIds": [self.label_id]}
        if taken:
            body["removeLabelIds"] = ["UNREAD"]
        users.messages().modify(userId="me", id=msg_id, body=body).execute()


    def _too_small(self, raw: bytes) -> str:
        """Return a reason if the image looks like a logo/icon, else ''."""
        if len(raw) < self.min_image_kb * 1024:
            return f"{len(raw) // 1024} KB"
        try:
            import pymupdf
            pix = pymupdf.Pixmap(raw)
            w, h = pix.width, pix.height
        except Exception:  # noqa: BLE001 - unreadable image: let the job report it
            return ""
        if min(w, h) < self.min_image_px:
            return f"{w}x{h} px"
        return ""


def _headers(part) -> dict:
    return {h["name"].lower(): h["value"] for h in part.get("headers", []) or []}


def _referenced_cids(payload) -> set[str]:
    """Content-IDs used by the HTML body (<img src="cid:...">)."""
    cids: set[str] = set()
    for part in _walk_parts(payload):
        if part.get("mimeType") != "text/html":
            continue
        data = part.get("body", {}).get("data")
        if not data:
            continue
        html = base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
        cids.update(c.strip().lower() for c in re.findall(r"cid:([^\"'\s>)]+)", html, re.I))
    return cids


def _is_embedded_image(part, cids: set[str]) -> bool:
    """True for images displayed inside the email body, such as signature
    logos or social-network icons, which are not real attachments."""
    headers = _headers(part)
    cid = headers.get("content-id", "").strip().strip("<>").lower()
    if cid and cid in cids:
        return True          # shown in the HTML, even if marked "attachment"
    disposition = headers.get("content-disposition", "").lower()
    return disposition.startswith("inline") and bool(cid)


def _walk_parts(part):
    yield part
    for sub in part.get("parts", []) or []:
        yield from _walk_parts(sub)
