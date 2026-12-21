"""Multi-connection downloads for plain video files (the Download-Manager speed trick).

The file is split into pieces fetched over several connections at once. Progress is saved
next to the partial file, so a cancelled or failed download resumes where it stopped.
Used only when it helps: plain http(s) files of a decent size, on servers that accept
range requests — never for YouTube, which slows down downloads split this way.
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time

import yt_dlp
from yt_dlp.downloader.common import FileDownloader
from yt_dlp.networking import Request
from yt_dlp.utils import DownloadError, determine_protocol, mimetype2ext
from yt_dlp.utils._utils import _UnsafeExtensionError

_SAFE_EXTS = _UnsafeExtensionError.ALLOWED_EXTENSIONS

PIECE = 4 * 1024 * 1024          # bytes per piece
MIN_SIZE = 8 * 1024 * 1024       # smaller files aren't worth splitting
BLOCK = 256 * 1024
PIECE_RETRIES = 8


def _total_from_content_range(value: str | None) -> int:
    try:
        return int((value or "").rsplit("/", 1)[1])
    except (IndexError, ValueError):
        return 0


class ParallelHttpFD(FileDownloader):
    FD_NAME = "parallel"

    def real_download(self, filename, info_dict):
        url = info_dict["url"]
        headers = dict(info_dict.get("http_headers") or {})
        total = info_dict["_vdl_total"]
        connections = max(2, int(self.params.get("vdl_connections") or 8))
        tmp = self.temp_name(filename)
        state_path = tmp + ".vdlparts"

        # ---- resume state: which pieces are already complete
        done: set[int] = set()
        if os.path.isfile(tmp) and os.path.getsize(tmp) == total and os.path.isfile(state_path):
            try:
                with open(state_path, encoding="utf-8") as f:
                    saved = json.load(f)
                if saved.get("url_total") == total:
                    done = set(saved.get("done", []))
            except (OSError, ValueError):
                done = set()
        if not done:
            os.makedirs(os.path.dirname(os.path.abspath(tmp)), exist_ok=True)
            with open(tmp, "wb") as f:
                f.truncate(total)      # reserve the full size; pieces are written in place

        pieces = [(i, s, min(s + PIECE, total) - 1) for i, s in enumerate(range(0, total, PIECE))]
        todo: queue.Queue = queue.Queue()
        for p in pieces:
            if p[0] not in done:
                todo.put(p)

        lock = threading.Lock()
        stop = threading.Event()
        state = {"bytes": sum(min(PIECE, total - i * PIECE) for i in done), "error": None}
        resumed_bytes = state["bytes"]

        def save_state():
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump({"url_total": total, "done": sorted(done)}, f)

        def fetch_piece(fh, idx, start, end):
            for attempt in range(PIECE_RETRIES):
                written = 0
                try:
                    req = Request(url, headers={**headers, "Range": f"bytes={start}-{end}"})
                    with self.ydl.urlopen(req) as resp:
                        if resp.status != 206:
                            raise DownloadError(f"server ignored the range request (HTTP {resp.status})")
                        fh.seek(start)
                        while not stop.is_set():
                            chunk = resp.read(BLOCK)
                            if not chunk:
                                break
                            fh.write(chunk)
                            written += len(chunk)
                            with lock:
                                state["bytes"] += len(chunk)
                    if stop.is_set():
                        raise InterruptedError
                    if written != end - start + 1:
                        raise DownloadError(f"piece {idx} came back short ({written} of {end - start + 1} bytes)")
                    with lock:
                        done.add(idx)
                        save_state()
                    return
                except InterruptedError:
                    with lock:
                        state["bytes"] -= written
                    return
                except Exception as exc:  # noqa: BLE001 — retry this piece
                    with lock:
                        state["bytes"] -= written
                    if attempt == PIECE_RETRIES - 1:
                        raise DownloadError(f"piece {idx} failed: {exc}") from exc
                    time.sleep(min(2 ** attempt, 10))

        def worker():
            try:
                with open(tmp, "r+b") as fh:
                    while not stop.is_set():
                        try:
                            idx, start, end = todo.get_nowait()
                        except queue.Empty:
                            return
                        fetch_piece(fh, idx, start, end)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    state["error"] = state["error"] or exc
                stop.set()

        threads = [threading.Thread(target=worker, daemon=True) for _ in range(connections)]
        for t in threads:
            t.start()

        start_time = time.time()
        recent: list[tuple[float, int]] = []   # (time, bytes) samples for a smooth speed
        try:
            while any(t.is_alive() for t in threads):
                time.sleep(0.25)
                now, got = time.time(), state["bytes"]
                recent.append((now, got))
                recent = [r for r in recent if now - r[0] <= 4]
                speed = ((got - recent[0][1]) / (now - recent[0][0])) if now - recent[0][0] > 0.5 else None
                self._hook_progress({
                    "status": "downloading", "downloaded_bytes": got, "total_bytes": total,
                    "tmpfilename": tmp, "filename": filename, "speed": speed,
                    "eta": (total - got) / speed if speed else None,
                    "elapsed": now - start_time, "ctx_id": info_dict.get("ctx_id"),
                }, info_dict)   # a hook may raise (e.g. the user pressed Cancel)
        except BaseException:
            stop.set()
            for t in threads:
                t.join(timeout=10)
            raise
        for t in threads:
            t.join()

        if state["error"] or len(done) != len(pieces):
            raise DownloadError(str(state["error"] or "download incomplete"))

        try:
            os.remove(state_path)
        except OSError:
            pass
        self.try_rename(tmp, filename)
        self._hook_progress({
            "status": "finished", "downloaded_bytes": total, "total_bytes": total,
            "filename": filename, "elapsed": time.time() - start_time,
            "ctx_id": info_dict.get("ctx_id"),
        }, info_dict)
        self.to_screen(f"[parallel] {total - resumed_bytes} bytes over {connections} connections")
        return True


MEDIA_EXTS = {"mp4", "m4v", "webm", "mkv", "mov", "flv", "avi", "3gp", "wmv", "ts", "mpg", "mpeg",
              "ogv", "m4a", "mp3", "aac", "ogg", "opus", "wav", "flac"}


class VdlYoutubeDL(yt_dlp.YoutubeDL):
    """YoutubeDL that hands big plain files to ParallelHttpFD when the server allows it, and
    names files by what they contain when a site serves video from an address like get.php."""

    # ---- file extensions ------------------------------------------------------------------
    # File hosts often serve video from addresses such as /get_file.php?id=42. yt-dlp takes the
    # extension from the address and then refuses to save a ".php" file (a safety rule against
    # sites planting scripts). Keep the rule, but name the file after the real media type.
    def process_video_result(self, info_dict, download=True):
        for fmt in info_dict.get("formats") or [info_dict]:
            self._fix_ext(fmt, info_dict)
        if info_dict.get("formats") and info_dict.get("ext") not in (None, *_SAFE_EXTS):
            info_dict.pop("ext", None)
        return super().process_video_result(info_dict, download=download)

    def _fix_ext(self, fmt: dict, info: dict):
        ext = fmt.get("ext")
        if not ext or ext in _SAFE_EXTS:
            return
        proto = str(fmt.get("protocol") or determine_protocol({"url": fmt.get("url", "")}))
        if proto.startswith("m3u8") or "dash" in proto:
            new = "mp4"
        elif fmt.get("vcodec") == "none" and fmt.get("acodec") not in (None, "none"):
            new = "m4a"
        else:
            new = self._probe_media_ext(fmt, info) or "mp4"
        self.write_debug(f"[vdl] '{ext}' is not a media extension; saving as .{new}")
        fmt["ext"] = new

    def _probe_media_ext(self, fmt: dict, info: dict) -> str | None:
        """Ask the server what the file really is (Content-Type) without downloading it."""
        url = fmt.get("url")
        if not url or not url.lower().startswith(("http://", "https://")):
            return None
        headers = dict(fmt.get("http_headers") or info.get("http_headers") or {})
        try:
            with self.urlopen(Request(url, headers={**headers, "Range": "bytes=0-0"})) as resp:
                ctype = resp.headers.get("Content-Type", "")
        except Exception:  # noqa: BLE001
            return None
        guess = mimetype2ext(ctype.split(";")[0].strip()) if ctype else None
        return guess if guess in MEDIA_EXTS else None

    def dl(self, name, info, subtitle=False, test=False):
        if not test and not subtitle and name != "-" and self._use_parallel(info):
            fd = ParallelHttpFD(self, self.params)
            for ph in self._progress_hooks:
                fd.add_progress_hook(ph)
            new_info = self._copy_infodict(info)
            if new_info.get("http_headers") is None:
                new_info["http_headers"] = self._calc_headers(new_info)
            return fd.download(name, new_info, subtitle)
        return super().dl(name, info, subtitle=subtitle, test=test)

    def _use_parallel(self, info) -> bool:
        if (self.params.get("vdl_connections") or 1) < 2:
            return False
        if info.get("protocol") not in ("http", "https") or not info.get("url"):
            return False
        if str(info.get("extractor_key", "")).lower().startswith("youtube"):
            return False                     # YouTube penalises split downloads
        if info.get("impersonate") or self.params.get("impersonate"):
            return False                     # impersonated sessions aren't safe to share across threads
        known = info.get("filesize") or info.get("filesize_approx")
        if known and known < MIN_SIZE:
            return False
        # Probe: does the server accept range requests, and how big is the file?
        headers = dict(info.get("http_headers") or self._calc_headers(info))
        try:
            with self.urlopen(Request(info["url"], headers={**headers, "Range": "bytes=0-0"})) as resp:
                total = _total_from_content_range(resp.headers.get("Content-Range"))
                ok = resp.status == 206 and total >= MIN_SIZE
        except Exception:  # noqa: BLE001 — fall back to the normal downloader
            return False
        if ok:
            info["_vdl_total"] = total
        return ok
