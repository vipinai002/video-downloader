"""Download engine: a thin, GUI-agnostic wrapper around yt-dlp.

analyze(url)              -> MediaInfo (title, thumbnail, quality choices...)
Downloader(...).run()     -> downloads one link, reporting progress via a callback
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import sys
import threading
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

import yt_dlp
from yt_dlp.utils import (DownloadCancelled, DownloadError, ThrottledDownload, YoutubeDLError,
                          decode_packed_codes, urljoin)

from .parallel import VdlYoutubeDL

# ---------------------------------------------------------------- helpers


def app_dir() -> str:
    """Folder the app runs from (works both from source and as a PyInstaller exe)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_ffmpeg() -> str | None:
    """Prefer an ffmpeg shipped next to the app (bin/ffmpeg.exe), else the one on PATH."""
    for candidate in (
        os.path.join(app_dir(), "bin", "ffmpeg.exe"),
        os.path.join(getattr(sys, "_MEIPASS", ""), "bin", "ffmpeg.exe"),
    ):
        if os.path.isfile(candidate):
            return os.path.dirname(candidate)
    found = shutil.which("ffmpeg")
    return os.path.dirname(found) if found else None


def available_js_runtimes() -> dict:
    """YouTube needs a JavaScript runtime to solve its download challenges. One shipped with the app
    (bin/) is preferred, so nothing has to be installed on the PC."""
    names = ("deno", "node", "bun")
    for name in names:
        bundled = os.path.join(app_dir(), "bin", f"{name}.exe")
        if os.path.isfile(bundled):
            return {name: {"path": bundled}}
    runtimes = {name: {} for name in names if shutil.which(name)}
    return runtimes or {"deno": {}}


def safe_filename(name: str, limit: int = 120) -> str:
    """Make a page title usable as a Windows file name inside a yt-dlp output template."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")[:limit].strip(" .") or "video"
    return name.replace("%", "%%")   # '%' is special in yt-dlp templates


def human_size(n: float | None) -> str:
    if not n:
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.2f} TB"


def human_time(sec: float | None) -> str:
    if sec is None:
        return "--:--"
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ---------------------------------------------------------------- quality presets


@dataclass
class Quality:
    key: str      # stable id, e.g. "best", "1080", "mp3"
    label: str    # shown in the dropdown


BEST = Quality("best", "Best available (MP4)")
AUDIO_MP3 = Quality("mp3", "Audio only – MP3")
AUDIO_M4A = Quality("m4a", "Audio only – M4A (original quality)")
STANDARD_HEIGHTS = (2160, 1440, 1080, 720, 480, 360)


def default_qualities() -> list[Quality]:
    """Choices shown before a link has been analyzed."""
    return [BEST] + [Quality(str(h), f"{h}p") for h in (1080, 720, 480)] + [AUDIO_MP3, AUDIO_M4A]


def format_options(quality_key: str) -> dict:
    """Translate a quality key into yt-dlp options."""
    if quality_key == "mp3":
        return {
            "format": "bestaudio/best",
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}],
        }
    if quality_key == "m4a":
        return {
            "format": "bestaudio[ext=m4a]/bestaudio/best",
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}],
        }
    if quality_key.isdigit():
        h = int(quality_key)
        fmt = f"bv*[height<={h}]+ba/b[height<={h}]/bv*+ba/b"
    else:
        fmt = "bv*+ba/b"
    return {
        "format": fmt,
        # Highest resolution first; at equal resolution prefer H.264/AAC so the MP4 plays everywhere.
        "format_sort": ["res", "vcodec:h264", "acodec:m4a"],
        "merge_output_format": "mp4",
    }


# ---------------------------------------------------------------- analysis


@dataclass
class MediaInfo:
    url: str
    title: str
    site: str = ""
    uploader: str = ""
    duration: float | None = None
    thumbnail: str | None = None
    is_playlist: bool = False
    entry_count: int = 0
    qualities: list[Quality] = field(default_factory=default_qualities)
    playlist_url: str | None = None   # a video link that also names a real playlist -> offer it


def youtube_playlist_of(url: str) -> str | None:
    """For a YouTube *video* link carrying ?list=..., return the playlist's own link — unless it's a
    Mix (list IDs starting RD/UL): those are endless auto-generated radio lists, not real playlists."""
    try:
        parts = urllib.parse.urlparse(url)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if not (host == "youtu.be" or host.endswith("youtube.com")):
        return None
    list_id = (urllib.parse.parse_qs(parts.query).get("list") or [""])[0]
    if not list_id or list_id.upper().startswith(("RD", "UL")):
        return None
    return f"https://www.youtube.com/playlist?list={list_id}"


class _QuietLogger:
    """Swallow yt-dlp's console output (a windowed .exe has no console to write to).
    Errors still reach us as exceptions."""
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


_VIMEO_PAGE = re.compile(r"^https?://(?:www\.)?vimeo\.com/(\d+)(?:/([0-9a-f]{6,}))?/?(?:[?#].*)?$", re.I)


def vimeo_player_url(url: str) -> str | None:
    """vimeo.com/<id> pages now demand a login; the player URL for the same video usually doesn't."""
    m = _VIMEO_PAGE.match(url.strip())
    if not m:
        return None
    vid, unlisted_hash = m.groups()
    return f"https://player.vimeo.com/video/{vid}" + (f"?h={unlisted_hash}" if unlisted_hash else "")


def base_options(cookies_browser: str | None = None) -> dict:
    opts = {
        "logger": _QuietLogger(),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "js_runtimes": available_js_runtimes(),
        "windowsfilenames": True,
        "retries": 10,
        "fragment_retries": 10,
        "concurrent_fragment_downloads": 4,   # parallel pieces for HLS/DASH streams = faster
        "socket_timeout": 30,
    }
    ff = find_ffmpeg()
    if ff:
        opts["ffmpeg_location"] = ff
    if cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    return opts


EXPIRED_STREAM = ("The site wouldn't hand over this video, even when asked as a browser and through its "
                  "video page. If the link was sent a while ago it has probably expired: press play on the "
                  "video again and resend it from the extension. If a freshly sent link fails too, this "
                  "site blocks downloads. Hover over this message for the site's exact reply.")


def raw_error(exc: Exception) -> str:
    """yt-dlp's own wording, trimmed, for the hover tip on a failed row."""
    msg = re.sub(r"\s+", " ", str(exc).replace("ERROR: ", "")).strip()
    msg = re.sub(r"\s*\(caused by .*\)\s*$", "", msg)
    return msg[:600]


_fingerprint_checked = False
_fingerprint = None


def browser_fingerprint():
    """A Chrome network fingerprint target if curl_cffi is available, else None."""
    global _fingerprint_checked, _fingerprint
    if not _fingerprint_checked:
        _fingerprint_checked = True
        try:
            from yt_dlp.networking.impersonate import ImpersonateTarget
            target = ImpersonateTarget("chrome")
            with yt_dlp.YoutubeDL({"quiet": True, "logger": _QuietLogger()}) as ydl:
                if ydl._impersonate_target_available(target):
                    _fingerprint = target
        except Exception:  # noqa: BLE001
            _fingerprint = None
    return _fingerprint


_MEDIA_URL = re.compile(
    r"""(?P<q>["'])(?P<u>(?:https?:)?//[^"'\s<>]+?\.(?P<e>m3u8|mpd|mp4|webm)(?:\?[^"'\s<>]*)?|"""
    r"""/[^"'\s<>]+?\.(?P<e2>m3u8|mpd|mp4|webm)(?:\?[^"'\s<>]*)?)(?P=q)""", re.I)
_SKIP_MEDIA = re.compile(r"preview|thumb|trailer|sprite|teaser|/ads?/|vast|banner", re.I)


def media_links_in_page(html: str, page_url: str) -> str | None:
    """Find the video address in a player page, including scripts packed with eval(function(p,a,c,k,e,d)…).
    Returns a link only when the page clearly holds one video: exactly one stream manifest
    (.m3u8/.mpd), or failing that exactly one video file. Otherwise None — never a guess."""
    texts = [html]
    for packed in re.findall(r"eval\(function\(p,a,c,k,e,[rd]\).*?\.split\(['\"]\|['\"]\)", html, re.S):
        try:
            texts.append(decode_packed_codes(packed))
        except Exception:  # noqa: BLE001 – not decodable: skip it
            pass
    manifests, files = set(), set()
    for text in texts:
        text = text.replace("\\/", "/")
        for m in _MEDIA_URL.finditer(text):
            url = urljoin(page_url, m.group("u"))
            if not url or _SKIP_MEDIA.search(url):
                continue
            ext = (m.group("e") or m.group("e2")).lower()
            (manifests if ext in ("m3u8", "mpd") else files).add(url)
    if len(manifests) == 1:
        return manifests.pop()
    if not manifests and len(files) == 1:
        return files.pop()
    return None


def link_dead(exc: Exception) -> bool:
    """The link itself no longer serves the video: refused, gone, or answered with a web page."""
    low = str(exc).lower()
    return "unsupported url" in low or bool(re.search(r"http error (401|403|404|410)", low))


USE_EXTENSION = ("In your browser, press play on the video, then click the Video Downloader extension and download "
                 "it from \"Videos caught on this page\".")


def friendly_error(exc: Exception, stream: bool = False) -> str:
    """stream: the link is a video stream caught by the browser extension. Those links carry a
    short-lived token; once it runs out the host answers with an error or sends you back to the
    video page (which reads as "unsupported URL")."""
    msg = str(exc)
    msg = msg.replace("ERROR: ", "").strip()
    msg = re.sub(r"\s*\(caused by .*\)\s*$", "", msg, flags=re.S)  # drop Python exception noise
    msg = re.sub(r"^\[[\w:]+\] [^:]+: ", "", msg)                   # drop "[generic] some-id: " prefix
    low = msg.lower()
    http = re.search(r"http error (\d{3})", low)
    if stream and link_dead(exc):
        return EXPIRED_STREAM
    if http:
        code = http.group(1)
        if code in ("401", "403") and not stream:
            return (f"This site refuses downloads from its page link (error {code}). {USE_EXTENSION}\n"
                    "If the video needs an account, sign in on the site first.")
        return {
            "404": "The page wasn't found (error 404). Check that the link is complete and still online.",
            "403": "The site refused the download (error 403). It may need you to be signed in "
                   "(see Settings → cookies) or it may block downloaders.",
            "410": "This video has been removed (error 410).",
            "429": "The site says too many requests (error 429). Wait a few minutes and try again.",
        }.get(code, f"The site returned an error ({code}). Try again later.")
    if "unsupported url" in low:
        return f"This site can't be read from its page link. {USE_EXTENSION}"
    if any(s in low for s in ("connection was reset", "forcibly closed", "connection aborted", "ssl_connect",
                              "recv failure", "closed abruptly", "timed out", "timeout", "getaddrinfo",
                              "could not resolve", "failed to resolve")):
        return ("The connection to this site was cut off or didn't open. Check that the site opens in your browser. "
                "Some internet providers block certain sites, and the app can't reach those either.")
    if "drm" in low:
        return "This video is DRM-protected (encrypted) and can't be downloaded."
    if "sign in" in low or "login" in low or "age" in low and "confirm" in low:
        return msg + "\n\nTip: in Settings, choose a browser where you're signed in to use its cookies."
    if "could not copy" in low and "cookie" in low:
        return msg + "\n\nTip: close that browser completely and try again, or pick Firefox in Settings."
    if "please report this issue" in low or "no video formats" in low or "unable to extract" in low:
        return f"The video on this page couldn't be found from its link. {USE_EXTENSION}"
    return msg


def analyze(url: str, cookies_browser: str | None = None) -> MediaInfo:
    """Look up a link without downloading. MediaInfo.url is the link to download
    (it can differ from the input, e.g. the Vimeo player fallback)."""
    url = url.strip()
    # noplaylist: a link to one video that also carries a playlist (…watch?v=X&list=Y) means that
    # video. Pure playlist links (…/playlist?list=Y) are still read as playlists.
    opts = base_options(cookies_browser) | {"skip_download": True, "extract_flat": "in_playlist",
                                            "noplaylist": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
        except DownloadError as exc:
            fallback = vimeo_player_url(url)
            if not fallback or "logged-in" not in str(exc):
                raise
            url = fallback
            info = ydl.extract_info(url, download=False)

    if info.get("_type") == "playlist" or info.get("entries") is not None:
        entries = list(info.get("entries") or [])
        thumb = info.get("thumbnail")
        if not thumb:
            for e in entries:
                thumbs = (e or {}).get("thumbnails") or []
                if thumbs:
                    thumb = thumbs[-1].get("url")
                    break
        return MediaInfo(
            url=url,
            title=info.get("title") or "Playlist",
            site=info.get("extractor_key") or "",
            uploader=info.get("uploader") or info.get("channel") or "",
            thumbnail=thumb,
            is_playlist=True,
            entry_count=len(entries),
        )

    heights = sorted(
        {f["height"] for f in info.get("formats") or [] if f.get("height") and f.get("vcodec") != "none"},
        reverse=True,
    )
    qualities = [BEST]
    if heights:
        top = heights[0]
        shown = {h for h in STANDARD_HEIGHTS if h <= top} | {top}
        qualities += [Quality(str(h), f"{h}p") for h in sorted(shown, reverse=True)]
    qualities += [AUDIO_MP3, AUDIO_M4A]

    return MediaInfo(
        url=url,
        title=info.get("title") or "video",
        site=info.get("extractor_key") or "",
        uploader=info.get("uploader") or info.get("channel") or "",
        duration=info.get("duration"),
        thumbnail=info.get("thumbnail"),
        qualities=qualities,
        playlist_url=youtube_playlist_of(url),
    )


# ---------------------------------------------------------------- downloading


@dataclass
class Progress:
    status: str               # "downloading" | "processing" | "finished" | "error" | "cancelled"
    percent: float = 0.0      # 0..100, or -1 when unknown
    text: str = ""            # human-readable detail line
    title: str | None = None
    filepath: str | None = None
    item: str = ""            # "2 / 15" for playlists
    detail: str = ""          # errors: the site's exact reply, shown on hover


class Downloader:
    def __init__(self, url: str, quality_key: str, out_dir: str,
                 on_progress: Callable[[Progress], None],
                 cookies_browser: str | None = None, playlist: bool = False,
                 title: str | None = None, headers: dict | None = None,
                 connections: int = 8, reconnect_below: int = 1_000_000, stream: bool = False):
        """title: file name to use instead of the one yt-dlp finds (streams caught by the browser
        extension are often called 'master' or 'index'). headers: HTTP headers the browser used
        (Referer, User-Agent, Cookie) — many hosts only serve the stream to the page that embeds it.
        connections: parallel connections for plain files and stream pieces (not YouTube).
        reconnect_below: bytes/s; if YouTube stays slower than this, fetch a fresh link (0 = off)."""
        self.url = url
        self.quality_key = quality_key
        self.out_dir = out_dir
        self.on_progress = on_progress
        self.cookies_browser = cookies_browser
        self.playlist = playlist
        self.title = title
        self.headers = {k: v for k, v in (headers or {}).items() if v}
        self.connections = max(1, int(connections))
        self.reconnect_below = max(0, int(reconnect_below))
        self.stream = stream          # a stream link caught by the browser extension
        self._cancel = threading.Event()
        self._last_file: str | None = None
        # live-speed tracking for the YouTube auto-reconnect
        self._samples: deque[tuple[float, int]] = deque()
        self._sample_key = None
        self._slow_since: float | None = None
        self.reconnects = 0

    def cancel(self):
        self._cancel.set()

    # yt-dlp calls this many times per second while downloading
    def _hook(self, d: dict):
        if self._cancel.is_set():
            raise DownloadCancelled("Cancelled by user")
        info = d.get("info_dict") or {}
        item = ""
        if info.get("playlist_index") and info.get("n_entries"):
            item = f"{info['playlist_index']} / {info['n_entries']}"
        title = info.get("title")

        if d["status"] == "downloading":
            done = d.get("downloaded_bytes") or 0
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                pct = done / total * 100
            elif d.get("fragment_count"):
                pct = (d.get("fragment_index") or 0) / d["fragment_count"] * 100
            else:
                pct = -1
            live = self._live_speed(d.get("tmpfilename") or d.get("filename"), done)
            self._maybe_reconnect(info, live, done, total, pct, title, item)
            speed = live or d.get("speed")
            parts = [f"{human_size(done)} / {human_size(total)}" if total else human_size(done)]
            if speed:
                parts.append(f"{human_size(speed)}/s")
            if d.get("eta") is not None:
                parts.append(f"{human_time(d['eta'])} left")
            self.on_progress(Progress("downloading", pct, "  ·  ".join(parts), title, item=item))
        elif d["status"] == "finished":
            self._last_file = d.get("filename") or self._last_file
            self.on_progress(Progress("processing", 100, "Finishing up…", title, item=item))

    # ---- YouTube auto-reconnect -------------------------------------------------------------
    # YouTube sometimes serves a stream far slower than the connection allows; a fresh link often
    # lands on a faster server. yt-dlp's own ThrottledDownload signal re-fetches the link and
    # resumes the partial file. We raise it ourselves so the number of attempts stays capped.
    MAX_RECONNECTS = 6
    SLOW_FOR_SECONDS = 6
    SPEED_WINDOW = 5
    RECONNECT_SITES = ("youtube",)   # extractor names this applies to

    def _live_speed(self, key, done: int) -> float | None:
        """Speed over the last few seconds (yt-dlp's figure is an average since the start)."""
        now = time.monotonic()
        if key != self._sample_key or (self._samples and done < self._samples[-1][1]):
            self._samples.clear()
            self._sample_key = key
            self._slow_since = None
        self._samples.append((now, done))
        while now - self._samples[0][0] > self.SPEED_WINDOW:
            self._samples.popleft()
        t0, b0 = self._samples[0]
        return (done - b0) / (now - t0) if now - t0 >= 2 else None

    def _maybe_reconnect(self, info: dict, live, done, total, pct, title, item):
        if (not self.reconnect_below or live is None or not total
                or not str(info.get("extractor_key", "")).lower().startswith(self.RECONNECT_SITES)
                or info.get("protocol") not in ("http", "https")
                or total - done < 5 * 1024 * 1024):          # nearly done: not worth it
            self._slow_since = None
            return
        if live >= self.reconnect_below:
            self._slow_since = None
            return
        now = time.monotonic()
        if self._slow_since is None:
            self._slow_since = now
        elif now - self._slow_since >= self.SLOW_FOR_SECONDS and self.reconnects < self.MAX_RECONNECTS:
            self.reconnects += 1
            self._slow_since = None
            self._samples.clear()
            self.on_progress(Progress("downloading", pct,
                                      f"YouTube slowed to {human_size(live)}/s — switching server "
                                      f"({self.reconnects}/{self.MAX_RECONNECTS})…", title, item=item))
            raise ThrottledDownload()

    def _pp_hook(self, d: dict):
        if self._cancel.is_set():
            raise DownloadCancelled("Cancelled by user")
        names = {"Merger": "Merging video and audio…", "FFmpegExtractAudio": "Converting audio…",
                 "FFmpegVideoConvertor": "Converting…", "MoveFiles": "Saving…"}
        if d["status"] == "started":
            self.on_progress(Progress("processing", 100, names.get(d.get("postprocessor"), "Processing…")))
    def _post_hook(self, final_path: str):
        """Called by yt-dlp with the final file path once a video is completely done."""
        self._last_file = final_path

    # --- recovering a browser stream link that stopped working
    def _try(self, opts: dict, url: str) -> bool:
        """One more download attempt; False (not an exception) when it fails."""
        try:
            with VdlYoutubeDL(opts) as ydl:
                ydl.download([url])
            return True
        except DownloadCancelled:
            raise
        except (DownloadError, YoutubeDLError):
            if self._cancel.is_set():
                raise DownloadCancelled("Cancelled by user")
            return False

    def _recover_stream(self, opts: dict) -> bool:
        """A stream link from the browser was refused or answered with a web page. In order:
        1. the same link again, this time with a real browser's network fingerprint (many hosts sit
           behind Cloudflare-type shields that turn away anything that doesn't look like Chrome);
        2. the page that played it (the Referer), read by yt-dlp for a fresh link;
        3. that page scanned for the video address, including scripts packed with eval(…).
        Steps 2 and 3 only accept a page holding exactly one video, so we never grab an ad or a
        related video by mistake. Returns False when nothing worked."""
        if not self.stream:
            return False
        imp = browser_fingerprint()
        if imp is not None:
            self.on_progress(Progress("downloading", -1, "The site refused the link — trying again as a browser…"))
            if self._try(opts | {"impersonate": imp}, self.url):
                return True

        page = next((v for k, v in self.headers.items() if k.lower() == "referer"), "")
        if not page.startswith(("http://", "https://")) or page == self.url:
            return False
        self.on_progress(Progress("downloading", -1, "Getting a fresh link from the video page…"))
        page_opts = dict(opts)
        headers = {k: v for k, v in self.headers.items() if k.lower() != "referer"}
        page_opts["http_headers"] = headers
        if imp is not None:
            page_opts["impersonate"] = imp
        try:
            with VdlYoutubeDL(page_opts) as ydl:
                info = ydl.extract_info(page, download=False)
                if info and info.get("_type") != "playlist" and info.get("entries") is None:
                    ydl.process_ie_result(info, download=True)
                    return True
                return False      # several videos on the page: don't guess
        except DownloadCancelled:
            raise
        except (DownloadError, YoutubeDLError):
            if self._cancel.is_set():
                raise DownloadCancelled("Cancelled by user")

        try:
            with VdlYoutubeDL(page_opts) as ydl:
                html = ydl.urlopen(page).read(3_000_000).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 – page unreachable: nothing more to try
            return False
        found = media_links_in_page(html, page)
        if not found:
            return False
        page_opts["http_headers"] = headers | {"Referer": page}
        return self._try(page_opts, found)

    def run(self):
        os.makedirs(self.out_dir, exist_ok=True)
        template = "%(title).150B [%(id)s].%(ext)s"
        if self.title:
            tag = hashlib.sha1(self.url.encode()).hexdigest()[:6]   # keeps two streams from one page apart
            template = f"{safe_filename(self.title)} [{tag}].%(ext)s"
        if self.playlist:
            template = "%(playlist_title,playlist_id)s/%(playlist_index)03d - " + template
        opts = base_options(self.cookies_browser) | format_options(self.quality_key) | {
            "paths": {"home": self.out_dir, "temp": os.path.join(self.out_dir, ".vdl-temp")},
            "outtmpl": template,
            "noplaylist": not self.playlist,
            "ignoreerrors": "only_download" if self.playlist else False,
            "progress_hooks": [self._hook],
            "postprocessor_hooks": [self._pp_hook],
            "post_hooks": [self._post_hook],
            "continuedl": True,
            "vdl_connections": self.connections,                      # read by VdlYoutubeDL
            "concurrent_fragment_downloads": self.connections,       # HLS/DASH pieces in parallel
        }
        if self.headers:
            opts["http_headers"] = self.headers
        try:
            try:
                try:
                    with VdlYoutubeDL(opts) as ydl:
                        ydl.download([self.url])
                except DownloadError as exc:
                    if self._cancel.is_set() or not link_dead(exc) or not self._recover_stream(opts):
                        raise
            finally:
                try:  # remove the temp folder if nothing is left in it
                    os.rmdir(opts["paths"]["temp"])
                except OSError:
                    pass
        except DownloadCancelled:
            self.on_progress(Progress("cancelled", 0, "Cancelled"))
            return
        except (DownloadError, Exception) as exc:  # noqa: BLE001 – report anything to the user
            if self._cancel.is_set():
                self.on_progress(Progress("cancelled", 0, "Cancelled"))
            else:
                self.on_progress(Progress("error", 0, friendly_error(exc, stream=self.stream),
                                          detail=raw_error(exc)))
            return
        self.on_progress(Progress("finished", 100, "Done", filepath=self._last_file))
