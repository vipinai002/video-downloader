"""Keeps the download engine (yt-dlp) current without rebuilding the app.

Sites change often and yt-dlp follows with new releases. Once a day the app looks on PyPI (where yt-dlp
is officially published). A newer release is downloaded, checked against its published SHA-256, tried
out in a separate process, and only then used. If it ever fails to load, the built-in version is used.

  %LOCALAPPDATA%\\VideoDownloader\\engine\\state.json      {"active": "2026.12.12", "bad": [...], "checked": 0}
  %LOCALAPPDATA%\\VideoDownloader\\engine\\2026.12.12\\    unpacked yt-dlp + yt-dlp-ejs
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.metadata
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile

HOME = os.environ.get("VDL_DATA") or os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "VideoDownloader")
ENGINE_DIR = os.path.join(HOME, "engine")
STATE = os.path.join(ENGINE_DIR, "state.json")
PYPI = "https://pypi.org/pypi"
FILES = "https://files.pythonhosted.org/"
MAX_WHEEL = 40 * 1024 * 1024
CHECK_EVERY = 24 * 3600
_VERSION = re.compile(r"^\d{4}\.\d{1,2}\.\d{1,2}(\.\d+)?$")
_ENGINE_MODULES = ("yt_dlp", "yt_dlp_ejs", "vdl.engine", "vdl.parallel")


def _key(version: str) -> tuple:
    return tuple(int(n) for n in version.split("."))


def _load() -> dict:
    try:
        with open(STATE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(**changes):
    os.makedirs(ENGINE_DIR, exist_ok=True)
    data = {**_load(), **changes}
    tmp = f"{STATE}.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, STATE)


# ---------------------------------------------------------------- loading


def _use(folder: str):
    """Import the engine from this folder instead of the built-in one. Raises if it doesn't work."""
    sys.path.insert(0, folder)
    importlib.invalidate_caches()
    try:
        yt_dlp = importlib.import_module("yt_dlp")
        if not os.path.abspath(yt_dlp.__file__).startswith(os.path.abspath(folder)):
            raise ImportError("the built-in engine was loaded instead")
        importlib.import_module("vdl.engine")
    except Exception:
        sys.path.remove(folder)
        for name in list(sys.modules):
            if any(name == m or name.startswith(m + ".") for m in _ENGINE_MODULES):
                del sys.modules[name]
        importlib.invalidate_caches()
        raise


def activate():
    """Call before importing vdl.engine. Never raises: the built-in engine is always there."""
    try:
        state = _load()
        version = str(state.get("active") or "")
        if not _VERSION.match(version):
            return
        folder = os.path.join(ENGINE_DIR, version)
        if _key(version) > _key(importlib.metadata.version("yt-dlp")) or os.environ.get("VDL_ENGINE_FORCE"):
            try:
                _use(folder)
            except Exception:  # noqa: BLE001
                _save(active=None, bad=sorted({*state.get("bad", []), version}))
                return
        else:
            _save(active=None)      # the app itself has caught up
            version = ""
        for name in os.listdir(ENGINE_DIR):     # older engines are no longer needed
            if name != version and _VERSION.match(name):
                shutil.rmtree(os.path.join(ENGINE_DIR, name), ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass


def current() -> str:
    from yt_dlp.version import __version__
    return __version__


# ---------------------------------------------------------------- updating


def _get(url: str, limit: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "VideoDownloader"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("unexpectedly large download")
    return data


def _wheel(meta: dict) -> bytes:
    f = next(u for u in meta["urls"] if u["packagetype"] == "bdist_wheel" and not u.get("yanked"))
    if not f["url"].startswith(FILES):
        raise ValueError("unexpected download address")
    data = _get(f["url"], MAX_WHEEL)
    if hashlib.sha256(data).hexdigest() != f["digests"]["sha256"]:
        raise ValueError("the downloaded file is damaged")
    return data


def _try_out(folder: str) -> bool:
    """A separate copy of the app downloads a small local file with the new engine."""
    from .startup import app_command
    report = os.path.join(folder, "check.json")
    subprocess.run(app_command("--engine-check", folder, report), timeout=180, check=False,
                   env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        with open(report, encoding="utf-8") as f:
            return json.load(f).get("ok") is True
    except (OSError, ValueError):
        return False


def due() -> bool:
    last = _load().get("checked") or 0
    return not 0 <= time.time() - last < CHECK_EVERY


def update() -> str | None:
    """Fetch a newer engine if there is one. Returns its version (used from the next start) or None."""
    meta = json.loads(_get(f"{PYPI}/yt-dlp/json", 20 * 1024 * 1024))
    version = meta["info"]["version"]
    state = _load()
    forced = bool(os.environ.get("VDL_ENGINE_FORCE"))      # tests: replace even an equal version
    if not _VERSION.match(version):
        raise ValueError(f"unexpected version {version!r}")
    if state.get("active") == version and version != current():
        return version                          # already here, waiting for a restart
    if version in state.get("bad", []) or (_key(version) <= _key(current()) and not forced):
        _save(checked=time.time())
        return None
    # yt-dlp needs one exact release of its YouTube helper scripts
    ejs = next(m[1] for r in meta["info"]["requires_dist"] or []
               if (m := re.match(r"yt-dlp-ejs==([\w.]+)", r.replace(" ", ""))))
    ejs_meta = json.loads(_get(f"{PYPI}/yt-dlp-ejs/{ejs}/json", 5 * 1024 * 1024))
    os.makedirs(ENGINE_DIR, exist_ok=True)
    work = os.path.join(ENGINE_DIR, f"new-{os.getpid()}")
    shutil.rmtree(work, ignore_errors=True)
    try:
        for m in (meta, ejs_meta):
            with zipfile.ZipFile(io.BytesIO(_wheel(m))) as z:
                z.extractall(work)
        if not _try_out(work):
            _save(checked=time.time(), bad=sorted({*state.get("bad", []), version}))
            return None
        final = os.path.join(ENGINE_DIR, version)
        shutil.rmtree(final, ignore_errors=True)
        os.replace(work, final)
        _save(checked=time.time(), active=version)
        return version
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------- the try-out itself


def engine_check(folder: str, report: str):
    """VideoDownloader.exe --engine-check FOLDER REPORT.json"""
    result = {"ok": False}
    try:
        _use(folder)
        import tempfile
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from vdl import engine
        import yt_dlp_ejs  # noqa: F401
        data = os.urandom(1024 * 1024) * 9      # big enough to be split over connections

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_HEAD(self):  # noqa: N802
                self.do_GET()

            def do_GET(self):  # noqa: N802
                m = re.match(r"bytes=(\d+)-(\d*)$", self.headers.get("Range") or "")
                start = int(m[1]) if m else 0
                end = min(int(m[2] or len(data) - 1), len(data) - 1) if m else len(data) - 1
                self.send_response(206 if m else 200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                if m:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                self.end_headers()
                if self.command == "GET":
                    try:
                        self.wfile.write(data[start:end + 1])
                    except OSError:
                        pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as out:
            events = []
            engine.Downloader(f"http://127.0.0.1:{httpd.server_port}/check.mp4", "best", out, events.append).run()
            last = events[-1]
            result.update(status=last.status, text=last.text, version=current())
            if last.status == "finished":
                with open(last.filepath, "rb") as f:
                    result["ok"] = f.read() == data
        httpd.shutdown()
        import compileall
        compileall.compile_dir(folder, quiet=2)     # otherwise every start of the app would do this again
    except Exception as exc:  # noqa: BLE001
        result["error"] = repr(exc)
    with open(report, "w", encoding="utf-8") as f:
        json.dump(result, f)
