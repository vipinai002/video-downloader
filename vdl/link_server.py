"""Tiny local HTTP server so the browser extension can hand links to the app.

Listens on 127.0.0.1 only. Accepts requests only from browser extensions (Origin
chrome-extension:// / moz-extension://), so an ordinary website can't start downloads.

  GET  /ping  -> {"app": "VideoDownloader", "version": "..."}
  POST /hello {"browser", "version"}    the extension saying it's installed
  POST /add   {"url", "title"?, "page_url"?, "headers"?, "mode": "stream" | "page"}
"""
from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from . import __version__

PORT = 47815
_ALLOWED_ORIGINS = ("chrome-extension://", "moz-extension://", "extension://")
_ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
_FORWARDED_HEADERS = {"referer", "user-agent", "origin", "cookie"}
MAX_BODY = 256 * 1024


class _ExclusiveServer(ThreadingHTTPServer):
    """Python's HTTP server sets SO_REUSEADDR, which on Windows lets a second copy of the app bind the
    same port — requests then go to a random one. Claim the port exclusively instead."""
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def clean_hello(data: dict) -> dict | None:
    browser = str(data.get("browser") or "")
    version = str(data.get("version") or "")[:20]
    return {"browser": browser, "version": version} if browser in ("chrome", "brave", "edge") else None


def clean_request(data: dict) -> dict | None:
    """Validate and normalise what the extension sent. Returns None if unusable."""
    url = str(data.get("url") or "").strip()
    if not url.lower().startswith(("http://", "https://")) or len(url) > 8000:
        return None
    headers = {}
    for k, v in (data.get("headers") or {}).items():
        if isinstance(k, str) and isinstance(v, str) and k.lower() in _FORWARDED_HEADERS:
            # Title-Case the name the way yt-dlp expects ("User-Agent")
            headers["-".join(p.capitalize() for p in k.split("-"))] = v[:8000]
    return {
        "url": url,
        "title": str(data.get("title") or "").strip()[:300] or None,
        "page_url": str(data.get("page_url") or "")[:8000] or None,
        "headers": headers,
        "mode": "stream" if data.get("mode") == "stream" else "page",
    }


class LinkServer:
    def __init__(self, on_add: Callable[[dict], None], on_hello: Callable[[dict], None] = lambda _: None):
        self.on_add = on_add
        self.on_hello = on_hello
        self.httpd: ThreadingHTTPServer | None = None
        self.error: str | None = None

    def start(self) -> bool:
        on_add, on_hello = self.on_add, self.on_hello

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep quiet (no console in the .exe)
                pass

            def _reply(self, code: int, body: dict):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _trusted(self) -> bool:
                host_ok = self.headers.get("Host", "") in _ALLOWED_HOSTS          # blocks DNS rebinding
                origin_ok = self.headers.get("Origin", "").startswith(_ALLOWED_ORIGINS)
                return host_ok and origin_ok

            def do_OPTIONS(self):  # noqa: N802 — never grant CORS to web pages
                self.send_response(403)
                self.end_headers()

            def do_GET(self):  # noqa: N802
                # Browsers don't send Origin on simple GETs from extensions, so /ping only rejects
                # foreign origins. It reveals nothing but "the app is running"; /add stays strict.
                origin = self.headers.get("Origin", "")
                if self.headers.get("Host", "") not in _ALLOWED_HOSTS or (
                        origin and not origin.startswith(_ALLOWED_ORIGINS)):
                    return self._reply(403, {"error": "forbidden"})
                if self.path == "/ping":
                    return self._reply(200, {"app": "VideoDownloader", "version": __version__})
                self._reply(404, {"error": "not found"})

            def do_POST(self):  # noqa: N802
                if not self._trusted():
                    return self._reply(403, {"error": "forbidden"})
                if self.path not in ("/add", "/hello"):
                    return self._reply(404, {"error": "not found"})
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 < length <= MAX_BODY:
                    return self._reply(413, {"error": "bad size"})
                try:
                    data = json.loads(self.rfile.read(length))
                except ValueError:
                    return self._reply(400, {"error": "bad json"})
                if self.path == "/hello":
                    hello = clean_hello(data if isinstance(data, dict) else {})
                    if hello:
                        on_hello(hello)
                    return self._reply(200, {"ok": True})
                req = clean_request(data if isinstance(data, dict) else {})
                if not req:
                    return self._reply(400, {"error": "bad url"})
                on_add(req)
                self._reply(200, {"ok": True})

        try:
            self.httpd = _ExclusiveServer(("127.0.0.1", PORT), Handler)
        except OSError:
            self.error = ("Video Downloader is already open in another window — the browser extension "
                          "sends videos to that one. Close this window and use the other.")
            return False
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return True

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
