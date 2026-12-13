"""WhatsApp source using the official WhatsApp Business Cloud API (Meta).

Why not the WhatsApp Desktop app? It has no API: files are only saved when
someone clicks on them. Robots that drive WhatsApp Web (Selenium, etc.)
break often and can get the number banned. The Cloud API is the official,
stable way, and it is free for receiving messages.

How it works:
  customer sends a PDF/photo to the shop's WhatsApp Business number
  -> Meta calls our webhook (this small HTTP server)
  -> we download the media with the access token -> printing queue.

Setup (once):
 1. https://developers.facebook.com -> create app "Business" -> add WhatsApp.
 2. Register the shop's phone number (it must NOT be used in the normal
    WhatsApp app at the same time).
 3. Create a permanent access token (System User in Business Manager).
 4. Expose this server to the internet: e.g. `cloudflared tunnel --url
    http://localhost:8080` and put https://<tunnel>/webhook as the
    webhook URL in Meta, with your VERIFY_TOKEN. Subscribe to "messages".
"""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

from core.document import unique_path
from core.switches import Switches

GRAPH = "https://graph.facebook.com/v21.0"
MIME_EXT = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png"}

OnFile = Callable[[Path, str, str], None]


class WhatsAppSource(threading.Thread):
    def __init__(self, on_file: OnFile, inbox_dir: Path, access_token: str,
                 verify_token: str, app_secret: str = "", port: int = 8080,
                 log: Callable[[str], None] = print,
                 switches: Switches | None = None):
        super().__init__(daemon=True, name="whatsapp")
        self.switches = switches or Switches()
        self.on_file = on_file
        self.inbox_dir = inbox_dir
        self.access_token = access_token
        self.verify_token = verify_token
        self.app_secret = app_secret
        self.port = port
        self.log = log
        self.server: ThreadingHTTPServer | None = None
        self._seen: set[str] = set()   # Meta can resend the same message

    def stop(self):
        if self.server:
            self.server.shutdown()

    def run(self):
        source = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence default logging
                pass

            def do_GET(self):  # webhook verification by Meta
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                if (q.get("hub.mode") == ["subscribe"]
                        and q.get("hub.verify_token") == [source.verify_token]):
                    self._reply(200, q.get("hub.challenge", [""])[0])
                else:
                    self._reply(403, "forbidden")

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if source.app_secret and not source._valid_signature(
                        raw, self.headers.get("X-Hub-Signature-256", "")):
                    self._reply(403, "bad signature")
                    return
                self._reply(200, "ok")  # answer fast, Meta retries otherwise
                try:
                    source._handle_payload(json.loads(raw))
                except Exception as exc:  # noqa: BLE001
                    source.log(f"WhatsApp: error - {exc}")

            def _reply(self, code, text):
                self.send_response(code)
                self.end_headers()
                self.wfile.write(text.encode())

        try:
            self.server = ThreadingHTTPServer(("0.0.0.0", self.port), Handler)
        except OSError as exc:
            self.log(f"WhatsApp: cannot open port {self.port} - {exc}")
            return
        self.log(f"WhatsApp: webhook listening on port {self.port}")
        self.server.serve_forever()

    def _valid_signature(self, raw: bytes, header: str) -> bool:
        expected = "sha256=" + hmac.new(self.app_secret.encode(), raw,
                                        hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, header)

    def _handle_payload(self, payload: dict):
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                names = {c["wa_id"]: c.get("profile", {}).get("name", "")
                         for c in value.get("contacts", [])}
                for msg in value.get("messages", []):
                    if msg["id"] in self._seen:
                        continue
                    self._seen.add(msg["id"])
                    kind = msg.get("type")
                    if kind not in ("document", "image"):
                        continue
                    if not self.switches.whatsapp:
                        self.log("WhatsApp: disabled, message ignored")
                        continue
                    media = msg[kind]
                    phone = msg.get("from", "")
                    sender = f"{names.get(phone, '')} +{phone}".strip()
                    self._download(media, sender)

    def _api_get(self, url: str) -> bytes:
        req = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {self.access_token}"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()

    def _download(self, media: dict, sender: str):
        mime = media.get("mime_type", "").split(";")[0]
        ext = MIME_EXT.get(mime)
        if not ext:
            self.log(f"WhatsApp: ignored file type {mime} from {sender}")
            return
        if not self.switches.accepts("x" + ext):
            kind = "PDF" if ext == ".pdf" else "images"
            self.log(f"WhatsApp: ignored a file from {sender} ({kind} disabled)")
            return
        info = json.loads(self._api_get(f"{GRAPH}/{media['id']}"))
        data = self._api_get(info["url"])
        name = media.get("filename") or f"whatsapp_{media['id']}{ext}"
        if not name.lower().endswith(ext) and ext != ".jpg":
            name += ext
        path = unique_path(self.inbox_dir, name)
        path.write_bytes(data)
        self.log(f"WhatsApp: received {name} from {sender}")
        self.on_file(path, "WhatsApp", sender)
