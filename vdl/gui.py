"""Main window: paste a link -> pick quality -> download, with a live downloads list."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time

from PySide6.QtCore import QObject, QPoint, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QAction, QColor, QDesktopServices, QGuiApplication, QIcon, QPainter,
                           QPainterPath, QPalette, QPen, QPixmap)
from PySide6.QtNetwork import (QLocalServer, QLocalSocket, QNetworkAccessManager, QNetworkReply,
                               QNetworkRequest)
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton, QScrollArea,
                               QSizePolicy, QSpinBox, QSystemTrayIcon, QVBoxLayout, QWidget)

from . import APP_NAME, __version__, engine, startup, update
from .extension_guide import ExtensionDialog
from .link_server import LinkServer

ACCENT = "#2f6fdf"
URL_RE = re.compile(r"^(https?://)?([\w-]+\.)+[a-z]{2,}(/\S*)?$", re.I)
BROWSERS = [("", "Don't use cookies"), ("firefox", "Firefox"), ("chrome", "Chrome"),
            ("edge", "Microsoft Edge"), ("brave", "Brave"), ("opera", "Opera")]


def looks_like_url(text: str) -> bool:
    text = text.strip()
    return bool(text) and " " not in text and bool(URL_RE.match(text))


def normalize_url(text: str) -> str:
    text = text.strip()
    return text if re.match(r"^https?://", text, re.I) else "https://" + text


# ------------------------------------------------------------------ small widgets


def make_icon(size: int = 256) -> QPixmap:
    """App icon drawn in code: blue rounded square with a white download arrow."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, size, size, size * 0.22, size * 0.22)
    p.fillPath(path, QColor(ACCENT))
    pen = QPen(QColor("white"), size * 0.09, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    s = size
    p.drawLine(int(s * .5), int(s * .2), int(s * .5), int(s * .62))
    p.drawPolyline([QPoint(int(s * .3), int(s * .44)), QPoint(int(s * .5), int(s * .64)),
                    QPoint(int(s * .7), int(s * .44))])
    p.drawLine(int(s * .26), int(s * .8), int(s * .74), int(s * .8))
    p.end()
    return pm


class ElidedLabel(QLabel):
    """Single-line label that shows '…' instead of stretching the window."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text: str):  # noqa: N802 (Qt naming)
        self._full = text or ""
        self.setToolTip(self._full)
        self._refresh()

    def fullText(self) -> str:  # noqa: N802
        return self._full

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self._refresh()

    def _refresh(self):
        QLabel.setText(self, self.fontMetrics().elidedText(self._full, Qt.ElideRight, max(self.width(), 40)))


class Bridge(QObject):
    """Carries results from worker threads back to the GUI thread."""
    analyzed = Signal(int, object)        # token, MediaInfo
    analyze_failed = Signal(int, str)     # token, message
    progress = Signal(object, object)     # DownloadRow, engine.Progress
    hello = Signal(object)          # {"browser", "version"} — the extension said it's there
    engine_ready = Signal(str)      # version of a newly fetched download engine, or ""
    external = Signal(dict)               # a link sent by the browser extension


# ------------------------------------------------------------------ one download in the list


class DownloadRow(QFrame):
    done = Signal(object)  # emitted when the download stops for any reason

    def __init__(self, bridge: Bridge, url: str, title: str, quality: engine.Quality, out_dir: str,
                 cookies: str | None, playlist: bool, file_title: str | None = None,
                 headers: dict | None = None, source: str = "", stream: bool = False):
        super().__init__()
        self.setObjectName("row")
        self.bridge = bridge
        self.url, self.quality, self.out_dir = url, quality, out_dir
        self.cookies, self.playlist = cookies, playlist
        self.file_title, self.headers, self.stream = file_title, headers, stream
        self.state = "waiting"
        self.filepath: str | None = None
        self.downloader: engine.Downloader | None = None
        self._last_emit = 0.0
        self._title_from_url = title == url

        self.title = ElidedLabel(title)
        self.title.setObjectName("rowTitle")
        self.status = QLabel("Waiting…")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.bar.setRange(0, 1000)

        self.action_btn = QPushButton("Cancel")
        self.open_btn = QPushButton("Open")
        self.folder_btn = QPushButton("Show in folder")
        self.remove_btn = QPushButton("✕")
        self.remove_btn.setObjectName("flat")
        self.remove_btn.setToolTip("Remove from list (the file stays on disk)")
        self.remove_btn.setFixedWidth(30)
        for b in (self.action_btn, self.open_btn, self.folder_btn):
            b.setObjectName("small")
        self.action_btn.clicked.connect(self._on_action)
        self.open_btn.clicked.connect(self._open_file)
        self.folder_btn.clicked.connect(self._show_in_folder)
        self.remove_btn.clicked.connect(self._remove)

        tag = QLabel(source + ("Playlist · " if playlist else "")
                     + quality.label.replace("Best available (MP4)", "Best"))
        tag.setObjectName("tag")
        tag.setToolTip(url)   # hover to see which link this row downloads

        top = QHBoxLayout()
        top.addWidget(self.title, 1)
        top.addWidget(tag)
        top.addWidget(self.remove_btn)
        buttons = QHBoxLayout()
        buttons.addWidget(self.status, 1)
        buttons.addWidget(self.open_btn)
        buttons.addWidget(self.folder_btn)
        buttons.addWidget(self.action_btn)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 10, 10)
        lay.setSpacing(6)
        lay.addLayout(top)
        lay.addWidget(self.bar)
        lay.addLayout(buttons)
        self._sync_buttons()

    # --- lifecycle
    def start(self):
        self.state = "downloading"
        self.status.setText("Starting…")
        self.status.setToolTip("")
        self.status.setProperty("error", False)
        self._restyle(self.status)
        self.bar.setRange(0, 0)  # busy animation until we know the size
        self._sync_buttons()
        s = QSettings("VideoDownloader", "VideoDownloader")
        self.downloader = engine.Downloader(self.url, self.quality.key, self.out_dir, self._from_thread,
                                            cookies_browser=self.cookies, playlist=self.playlist,
                                            title=self.file_title, headers=self.headers,
                                            connections=int(s.value("connections", 8)),
                                            reconnect_below=int(s.value("reconnect_below", 1_000_000)),
                                            stream=self.stream)
        threading.Thread(target=self.downloader.run, daemon=True).start()

    def cancel(self):
        if self.downloader and self.state in ("downloading", "processing"):
            self.downloader.cancel()
            self.status.setText("Cancelling…")
        elif self.state == "waiting":
            self.state = "cancelled"
            self.status.setText("Cancelled")
            self._sync_buttons()
            self.done.emit(self)

    def _from_thread(self, p: engine.Progress):
        # Called on the download thread: throttle progress spam, always pass state changes.
        now = time.monotonic()
        if p.status == "downloading" and now - self._last_emit < 0.15:
            return
        self._last_emit = now
        self.bridge.progress.emit(self, p)

    def apply(self, p: engine.Progress):
        """Runs on the GUI thread."""
        if p.title and self._title_from_url and not self.playlist and not self.file_title:
            self.title.setText(p.title)   # downloaded without a lookup: show the real title once known
            self._title_from_url = False
        prefix = f"Video {p.item.replace(' / ', ' of ')}  ·  " if p.item else ""
        if p.status == "downloading":
            self.state = "downloading"
            if p.percent < 0:
                self.bar.setRange(0, 0)
            else:
                self.bar.setRange(0, 1000)
                self.bar.setValue(int(p.percent * 10))
            pct = f"{p.percent:.0f}%  ·  " if p.percent >= 0 else ""
            self.status.setText(prefix + pct + p.text)
        elif p.status == "processing":
            self.state = "processing"
            self.bar.setRange(0, 0)
            self.status.setText(prefix + p.text)
        elif p.status in ("finished", "error", "cancelled"):
            self.state = p.status
            self.bar.setRange(0, 1000)
            if p.status == "finished":
                self.filepath = p.filepath
                self.bar.setValue(1000)
                size = ""
                if self.filepath and os.path.isfile(self.filepath) and not self.playlist:
                    size = "  ·  " + engine.human_size(os.path.getsize(self.filepath))
                self.status.setText(("Playlist done" if self.playlist else "Done") + size)
            else:
                self.bar.setValue(0)
                self.status.setText(p.text)
                self.status.setToolTip(p.detail if p.status == "error" else "")
                self.status.setProperty("error", p.status == "error")
                self._restyle(self.status)
            self._sync_buttons()
            self.done.emit(self)

    # --- buttons
    def _sync_buttons(self):
        running = self.state in ("waiting", "downloading", "processing")
        finished = self.state == "finished"
        self.action_btn.setVisible(self.state != "finished")
        self.action_btn.setText("Cancel" if running else "Retry")
        self.open_btn.setVisible(finished and not self.playlist and bool(self.filepath))
        self.folder_btn.setVisible(finished)
        self.remove_btn.setVisible(not running)

    def _on_action(self):
        if self.state in ("waiting", "downloading", "processing"):
            self.cancel()
        else:  # retry: yt-dlp resumes partial downloads automatically
            self.state = "waiting"
            self.status.setText("Waiting…")
            self.status.setProperty("error", False)
            self._restyle(self.status)
            self._sync_buttons()
            self.window().queue_changed()

    def _open_file(self):
        if self.filepath and os.path.exists(self.filepath):
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.filepath))

    def _show_in_folder(self):
        path = self.filepath
        if path and os.path.exists(path) and sys.platform == "win32":
            subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
        else:
            folder = os.path.dirname(path) if path and os.path.exists(path) else self.out_dir
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _remove(self):
        self.setParent(None)
        self.deleteLater()

    @staticmethod
    def _restyle(w):
        w.style().unpolish(w)
        w.style().polish(w)


# ------------------------------------------------------------------ settings dialog


class SettingsDialog(QDialog):
    def __init__(self, settings: QSettings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.settings = settings
        self.setMinimumWidth(600)

        self.quality = QComboBox()
        for q in engine.default_qualities():
            self.quality.addItem(q.label, q.key)
        self._select(self.quality, settings.value("quality", "best"))

        self.cookies = QComboBox()
        for key, label in BROWSERS:
            self.cookies.addItem(label, key)
        self._select(self.cookies, settings.value("cookies", ""))
        cookie_note = QLabel("Use this for videos that need you to be signed in or to confirm your age. "
                             "Sign in on the site in that browser first. Firefox works most reliably; "
                             "Chrome and Edge usually need to be fully closed while downloading.")
        cookie_note.setWordWrap(True)
        cookie_note.setObjectName("muted")

        self.max_parallel = QSpinBox()
        self.max_parallel.setRange(1, 6)
        self.max_parallel.setValue(int(settings.value("max_parallel", 3)))

        self.clipboard = QCheckBox("Fill in video links I copy, when I switch to this window")
        self.clipboard.setChecked(settings.value("clipboard", True, type=bool))
        self.to_tray = QCheckBox("Keep running next to the clock when I close the window (X)")
        self.to_tray.setChecked(settings.value("close_to_tray", True, type=bool))

        self.at_start = QCheckBox("Start with Windows, next to the clock")
        self.at_start.setChecked(startup.starts_with_windows())
        self.auto_update = QCheckBox("Keep the download engine up to date (checks once a day)")
        self.auto_update.setChecked(settings.value("engine_updates", True, type=bool))
        engine_note = QLabel("Sites change often; new engine versions keep downloads working. "
                             f"Now using {update.current()} of the open-source yt-dlp project.")
        engine_note.setWordWrap(True)
        engine_note.setObjectName("muted")

        self.connections = QSpinBox()
        self.connections.setRange(1, 16)
        self.connections.setValue(int(settings.value("connections", 8)))
        conn_note = QLabel("Splits video files and streams into pieces downloaded side by side — much "
                           "faster on file hosts and direct links. Not used for YouTube, which slows "
                           "split downloads down.")
        conn_note.setWordWrap(True)
        conn_note.setObjectName("muted")

        self.reconnect = QComboBox()
        for value, label in [(0, "Off"), (512 * 1024, "When slower than 512 KB/s"),
                             (1_000_000, "When slower than 1 MB/s"), (2_000_000, "When slower than 2 MB/s")]:
            self.reconnect.addItem(label, value)
        self._select(self.reconnect, int(settings.value("reconnect_below", 1_000_000)))
        reconnect_note = QLabel("YouTube sometimes sends a video far slower than your connection allows. "
                                "The app then fetches a fresh link (often a faster server) and continues "
                                "where it stopped — up to 6 times per video.")
        reconnect_note.setWordWrap(True)
        reconnect_note.setObjectName("muted")

        # A plain vertical layout (not QFormLayout): wrapped notes in a form get clipped.
        lay = QVBoxLayout(self)
        lay.setSpacing(6)

        def row(label: str, widget, note: QLabel | None = None):
            line = QHBoxLayout()
            name = QLabel(label)
            name.setFixedWidth(190)
            line.addWidget(name)
            line.addWidget(widget, 1)
            lay.addLayout(line)
            if note:
                note.setIndent(194)
                lay.addWidget(note)
            lay.addSpacing(6)

        row("Default quality", self.quality)
        row("Cookies from browser", self.cookies, cookie_note)
        row("Downloads at once", self.max_parallel)
        row("Connections per download", self.connections, conn_note)
        row("Reconnect slow YouTube", self.reconnect, reconnect_note)
        self.clipboard.setStyleSheet("margin-left: 194px")
        lay.addWidget(self.clipboard)
        self.to_tray.setStyleSheet("margin-left: 194px")
        lay.addWidget(self.to_tray)
        self.at_start.setStyleSheet("margin-left: 194px")
        lay.addWidget(self.at_start)
        self.auto_update.setStyleSheet("margin-left: 194px")
        lay.addWidget(self.auto_update)
        engine_note.setIndent(214)
        lay.addWidget(engine_note)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        lay.addSpacing(8)
        lay.addWidget(buttons)

    @staticmethod
    def _select(combo: QComboBox, key):
        i = combo.findData(key)
        combo.setCurrentIndex(max(i, 0))

    def _save(self):
        self.settings.setValue("quality", self.quality.currentData())
        self.settings.setValue("cookies", self.cookies.currentData())
        self.settings.setValue("max_parallel", self.max_parallel.value())
        self.settings.setValue("clipboard", self.clipboard.isChecked())
        self.settings.setValue("close_to_tray", self.to_tray.isChecked())
        self.settings.setValue("engine_updates", self.auto_update.isChecked())
        if self.at_start.isChecked() != startup.starts_with_windows():
            startup.set_start_with_windows(self.at_start.isChecked())
        self.settings.setValue("connections", self.connections.value())
        self.settings.setValue("reconnect_below", self.reconnect.currentData())
        self.accept()


# ------------------------------------------------------------------ browser extension help


# ------------------------------------------------------------------ main window


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(make_icon()))
        self.resize(760, 640)
        self.setMinimumSize(560, 460)

        self.settings = QSettings("VideoDownloader", "VideoDownloader")
        self.bridge = Bridge()
        self.bridge.analyzed.connect(self._on_analyzed)
        self.bridge.analyze_failed.connect(self._on_analyze_failed)
        self.bridge.progress.connect(lambda row, p: row.apply(p))
        self.net = QNetworkAccessManager(self)
        self._token = 0
        self.info: engine.MediaInfo | None = None
        self._last_clipboard = ""

        # --- link bar
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("Paste a video link — YouTube, Vimeo, X, any site…")
        self.url_edit.setClearButtonEnabled(True)
        self.url_edit.setObjectName("url")
        self.url_edit.returnPressed.connect(self.analyze)
        self.url_edit.textChanged.connect(self._on_text_changed)
        paste_btn = QPushButton("Paste")
        paste_btn.setToolTip("Paste the link from the clipboard and look it up")
        paste_btn.clicked.connect(self.paste_and_analyze)
        self.download_btn = QPushButton("Download")
        self.download_btn.setObjectName("primary")
        self.download_btn.setEnabled(False)
        self.download_btn.clicked.connect(self.start_download)
        link_row = QHBoxLayout()
        link_row.setSpacing(8)
        link_row.addWidget(self.url_edit, 1)
        link_row.addWidget(paste_btn)
        link_row.addWidget(self.download_btn)

        # --- preview card
        self.thumb = QLabel()
        self.thumb.setFixedSize(176, 99)
        self.thumb.setObjectName("thumb")
        self.thumb.setAlignment(Qt.AlignCenter)
        self.card_title = QLabel()
        self.card_title.setObjectName("cardTitle")
        self.card_title.setWordWrap(True)
        self.card_title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.card_meta = QLabel()
        self.card_meta.setObjectName("muted")
        self.card_meta.setWordWrap(True)
        self.quality_combo = QComboBox()
        self.quality_combo.setMinimumWidth(230)
        self.card_busy = QProgressBar()
        self.card_busy.setRange(0, 0)
        self.card_busy.setTextVisible(False)
        self.card_busy.setFixedHeight(4)
        q_row = QHBoxLayout()
        q_row.addWidget(QLabel("Quality"))
        q_row.addWidget(self.quality_combo)
        q_row.addStretch(1)
        text_col = QVBoxLayout()
        text_col.setSpacing(4)
        text_col.addWidget(self.card_title)
        text_col.addWidget(self.card_meta)
        text_col.addStretch(1)
        text_col.addLayout(q_row)
        # Shown when a video link also names a real playlist (never for YouTube Mixes).
        self.playlist_check = QCheckBox("Download the whole playlist instead")
        self.playlist_check.hide()
        self.playlist_check.toggled.connect(self._on_playlist_toggled)
        text_col.addWidget(self.playlist_check)
        card_inner = QHBoxLayout()
        card_inner.setSpacing(14)
        card_inner.addWidget(self.thumb, 0, Qt.AlignTop)
        card_inner.addLayout(text_col, 1)
        self.card = QFrame()
        self.card.setObjectName("card")
        card_lay = QVBoxLayout(self.card)
        card_lay.setContentsMargins(12, 12, 12, 12)
        card_lay.addLayout(card_inner)
        card_lay.addWidget(self.card_busy)
        self.card.hide()

        # --- save folder + settings
        self.folder_label = ElidedLabel()
        self.folder_label.setObjectName("muted")
        change_btn = QPushButton("Change…")
        change_btn.setObjectName("small")
        change_btn.clicked.connect(self.choose_folder)
        open_folder_btn = QPushButton("Open")
        open_folder_btn.setObjectName("small")
        open_folder_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.out_dir())))
        settings_btn = QPushButton("Settings")
        settings_btn.setObjectName("small")
        settings_btn.clicked.connect(self.open_settings)
        folder_row = QHBoxLayout()
        folder_row.addWidget(QLabel("Save to"))
        folder_row.addWidget(self.folder_label, 1)
        folder_row.addWidget(change_btn)
        folder_row.addWidget(open_folder_btn)
        folder_row.addSpacing(10)
        ext_btn = QPushButton("Browser extension")
        ext_btn.setObjectName("small")
        ext_btn.clicked.connect(lambda: self.open_extension_guide())
        folder_row.addWidget(ext_btn)
        folder_row.addWidget(settings_btn)
        self._refresh_folder()

        # --- downloads list
        header = QLabel("Downloads")
        header.setObjectName("section")
        self.clear_btn = QPushButton("Clear finished")
        self.clear_btn.setObjectName("flat")
        self.clear_btn.clicked.connect(self.clear_finished)
        head_row = QHBoxLayout()
        head_row.addWidget(header)
        head_row.addStretch(1)
        head_row.addWidget(self.clear_btn)

        self.list_host = QWidget()
        self.list_lay = QVBoxLayout(self.list_host)
        self.list_lay.setContentsMargins(0, 0, 4, 0)
        self.list_lay.setSpacing(8)
        self.empty_label = QLabel("Nothing yet. Paste a link above and press Download.")
        self.empty_label.setObjectName("muted")
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.list_lay.addWidget(self.empty_label)
        self.list_lay.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self.list_host)

        # --- layout
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)
        root.addLayout(link_row)
        self.error_label = QLabel()
        self.error_label.setObjectName("errorBox")
        self.error_label.setWordWrap(True)
        self.error_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.error_label.hide()
        root.addWidget(self.error_label)
        self.update_label = QLabel()          # "a newer engine is ready"
        self.update_label.setObjectName("muted")
        self.update_label.setWordWrap(True)
        self.update_label.linkActivated.connect(lambda _: self.restart())
        self.update_label.hide()
        root.addWidget(self.update_label)
        root.addWidget(self.card)
        root.addLayout(folder_row)
        root.addSpacing(4)
        root.addLayout(head_row)
        root.addWidget(scroll, 1)
        self.setCentralWidget(central)

        QGuiApplication.instance().applicationStateChanged.connect(self._on_app_state)
        QTimer.singleShot(300, self._check_clipboard)

        # Links from the browser extension arrive on a background thread -> hop to the GUI thread.
        self.bridge.external.connect(self.add_external)
        self.bridge.hello.connect(self._on_hello)
        self.bridge.engine_ready.connect(self._on_engine_ready)
        self.link_server = LinkServer(self.bridge.external.emit, self.bridge.hello.emit)
        if not self.link_server.start():
            self._show_error(self.link_server.error)

        self._quitting = False
        self._restart_args: list[str] | None = None
        self._updating = False
        self._engine_ready = False
        self._guide: ExtensionDialog | None = None
        self._upkeep = QTimer(self)
        self._upkeep.timeout.connect(self._look_for_engine)
        self._upkeep.start(30 * 60 * 1000)
        QTimer.singleShot(5000, self._look_for_engine)
        self.tray = self._make_tray() if QSystemTrayIcon.isSystemTrayAvailable() else None

    # ---------------------------------------------------------------- tray icon
    def _make_tray(self) -> QSystemTrayIcon:
        tray = QSystemTrayIcon(self.windowIcon(), self)
        tray.setToolTip(APP_NAME)
        menu = QMenu(self)
        open_act = QAction(f"Open {APP_NAME}", menu)
        open_act.triggered.connect(self.show_window)
        folder_act = QAction("Open downloads folder", menu)
        folder_act.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.out_dir())))
        quit_act = QAction("Quit", menu)
        quit_act.triggered.connect(self.quit_app)
        menu.addAction(open_act)
        menu.setDefaultAction(open_act)
        menu.addAction(folder_act)
        menu.addSeparator()
        menu.addAction(quit_act)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_click)
        tray.messageClicked.connect(self.show_window)
        tray.show()
        return tray

    def _on_tray_click(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.show_window()

    def show_window(self):
        """Bring the window back from the tray, the taskbar or behind other windows."""
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def _notify(self, title: str, text: str):
        if self.tray:
            self.tray.showMessage(title, text, self.windowIcon(), 5000)

    def _on_row_done(self, row: DownloadRow):
        """The list isn't visible from the tray, so say when something ends."""
        if self.isVisible():
            return
        if row.state == "finished":
            self._notify("Download finished", row.title.fullText())
        elif row.state == "error":
            self._notify("Download failed", f"{row.title.fullText()}\nClick to see why.")

    # ---------------------------------------------------------------- upkeep

    def _on_hello(self, hello: dict):
        self.settings.setValue(f"extension/{hello['browser']}", hello["version"])

    def open_extension_guide(self, first_time: bool = False):
        if self._guide:
            self._guide.raise_()
            return
        self._guide = ExtensionDialog(self, first_time)
        self._guide.exec()
        self._guide.deleteLater()
        self._guide = None

    def _look_for_engine(self):
        if self._engine_ready:
            self._restart_when_idle()
            return
        if self._updating or not self.settings.value("engine_updates", True, type=bool) or not update.due():
            return
        self._updating = True

        def work():
            try:
                version = update.update()
            except Exception:  # noqa: BLE001 — offline, or PyPI is down: try again later
                version = None
            self.bridge.engine_ready.emit(version or "")

        threading.Thread(target=work, daemon=True).start()

    def _on_engine_ready(self, version: str):
        self._updating = False
        if not version:
            return
        self._engine_ready = True
        self.update_label.setText(f"A newer download engine ({version}) is ready. It will be used the next time "
                                  "the app starts. <a href='#'>Restart now</a>")
        self.update_label.show()
        self._restart_when_idle()

    def _restart_when_idle(self):
        """Out of sight in the tray with nothing in the list: nobody will notice a restart."""
        if self.tray and not self.isVisible() and not self.rows() and not self._guide:
            self.restart("--tray")

    def restart(self, *args: str):
        self._restart_args = list(args)
        if not self.quit_app():
            self._restart_args = None

    def quit_app(self) -> bool:
        """Really exit (tray menu → Quit). Returns False if the user chose to keep downloading."""
        running = [r for r in self.rows() if r.state in ("downloading", "processing")]
        if running:
            self.show_window()
            ans = QMessageBox.question(
                self, "Downloads in progress",
                f"{len(running)} download(s) still running. Stop them and quit?\n"
                "Unfinished downloads resume where they left off if you download the same link again.")
            if ans != QMessageBox.Yes:
                return False
        self.shut_down()
        QApplication.instance().quit()
        return True

    def shut_down(self):
        """Stop everything without asking. Also used when Windows is signing out."""
        if self._quitting:
            return
        self._quitting = True
        self._upkeep.stop()
        for r in self.rows():
            if r.state in ("downloading", "processing"):
                r.cancel()
        self.link_server.stop()
        if self.tray:
            self.tray.hide()

    # ---------------------------------------------------------------- settings helpers
    def out_dir(self) -> str:
        default = os.path.join(os.path.expanduser("~"), "Downloads")
        return self.settings.value("out_dir", default)

    def cookies(self) -> str | None:
        return self.settings.value("cookies", "") or None

    def _refresh_folder(self):
        self.folder_label.setText(self.out_dir())

    def choose_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Save downloads to", self.out_dir())
        if d:
            self.settings.setValue("out_dir", os.path.normpath(d))
            self._refresh_folder()

    def open_settings(self):
        if SettingsDialog(self.settings, self).exec():
            self.queue_changed()

    # ---------------------------------------------------------------- clipboard
    def _on_app_state(self, state):
        if state == Qt.ApplicationActive:
            self._check_clipboard()

    def _check_clipboard(self):
        if not self.settings.value("clipboard", True, type=bool):
            return
        text = (QGuiApplication.clipboard().text() or "").strip()
        if text == self._last_clipboard:
            return
        self._last_clipboard = text
        if looks_like_url(text) and not self.url_edit.text().strip():
            self.url_edit.setText(text)
            self.analyze()

    def paste_and_analyze(self):
        text = (QGuiApplication.clipboard().text() or "").strip()
        self._last_clipboard = text
        if text:
            self.url_edit.setText(text)
            self.analyze()

    # ---------------------------------------------------------------- analysis
    def _on_text_changed(self, text: str):
        self.download_btn.setEnabled(looks_like_url(text))
        if self.info and normalize_url(text) not in (self.info.url, self._analyzed_input):
            self.info = None
            self.card.hide()
        if not text.strip():
            self.error_label.hide()

    def analyze(self):
        text = self.url_edit.text().strip()
        if not looks_like_url(text):
            if text:
                self._show_error("That doesn't look like a web link.")
            return
        url = normalize_url(text)
        self._analyzed_input = url
        self._video_info = self._playlist_info = None
        self._set_playlist_check(visible=False, checked=False)
        self._lookup(url, "Looking up the video…")

    def _lookup(self, url: str, busy_text: str):
        self._token += 1
        token = self._token
        self.info = None
        self.error_label.hide()
        self.card_title.setText(busy_text)
        self.card_meta.setText(url)
        self.thumb.setPixmap(QPixmap())
        self.thumb.setText("")
        self.quality_combo.clear()
        self.quality_combo.setEnabled(False)
        self.playlist_check.setEnabled(False)
        self.card_busy.show()
        self.card.show()
        cookies = self.cookies()

        def work():
            try:
                self.bridge.analyzed.emit(token, engine.analyze(url, cookies))
            except Exception as exc:  # noqa: BLE001
                self.bridge.analyze_failed.emit(token, engine.friendly_error(exc))

        threading.Thread(target=work, daemon=True).start()

    _analyzed_input = ""
    _video_info: engine.MediaInfo | None = None      # the single video, when a playlist is on offer
    _playlist_info: engine.MediaInfo | None = None   # that playlist, once looked up

    def _set_playlist_check(self, visible: bool, checked: bool):
        self.playlist_check.blockSignals(True)
        self.playlist_check.setChecked(checked)
        self.playlist_check.blockSignals(False)
        self.playlist_check.setVisible(visible)
        self.playlist_check.setEnabled(True)

    def _on_playlist_toggled(self, checked: bool):
        video = self._video_info
        if not video or not video.playlist_url:
            return
        if not checked:
            self._show_info(video)
        elif self._playlist_info:
            self._show_info(self._playlist_info)
        else:
            self._lookup(video.playlist_url, "Looking up the playlist…")

    def _on_analyzed(self, token: int, info: engine.MediaInfo):
        if token != self._token:
            return  # user moved on to another link
        if info.is_playlist and self.playlist_check.isChecked() and self._video_info:
            self._playlist_info = info              # result of ticking "whole playlist"
        elif info.playlist_url:
            self._video_info = info
            self._set_playlist_check(visible=True, checked=False)
        self._show_info(info)

    def _show_info(self, info: engine.MediaInfo):
        self.info = info
        self.playlist_check.setEnabled(True)
        self.card_busy.hide()
        self.card_title.setText(info.title)
        meta = [info.site.replace("Tab", "")] if info.site else []
        if info.is_playlist:
            meta.append(f"Playlist · {info.entry_count} videos")
        if info.duration:
            meta.append(engine.human_time(info.duration))
        if info.uploader:
            meta.append(info.uploader)
        self.card_meta.setText("  ·  ".join(meta))
        self.quality_combo.clear()
        for q in info.qualities:
            self.quality_combo.addItem(q.label, q.key)
        i = self.quality_combo.findData(self.settings.value("quality", "best"))
        self.quality_combo.setCurrentIndex(max(i, 0))
        self.quality_combo.setEnabled(True)
        self.download_btn.setText(f"Download all {info.entry_count}" if info.is_playlist else "Download")
        if info.thumbnail:
            self._load_thumb(info.thumbnail, self._token)
        else:
            self.thumb.setText("No preview")

    def _on_analyze_failed(self, token: int, message: str):
        if token != self._token:
            return
        if self.playlist_check.isChecked() and self._video_info:
            # The playlist couldn't be read (private, deleted…): fall back to the single video.
            self._set_playlist_check(visible=True, checked=False)
            self._show_info(self._video_info)
            self._show_error("Couldn't read the playlist.\n" + message)
            return
        self.card.hide()
        self._show_error("Couldn't read this link.\n" + message +
                         "\n\nYou can still press Download to try anyway.")

    def _show_error(self, text: str):
        self.error_label.setText(text)
        self.error_label.show()

    def _load_thumb(self, url: str, token: int):
        req = QNetworkRequest(QUrl(url))
        req.setHeader(QNetworkRequest.UserAgentHeader, "Mozilla/5.0")
        reply = self.net.get(req)

        def done():
            reply.deleteLater()
            if token != self._token or reply.error() != QNetworkReply.NoError:
                return
            pm = QPixmap()
            if pm.loadFromData(reply.readAll()):
                pm = pm.scaled(self.thumb.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                x = (pm.width() - self.thumb.width()) // 2
                y = (pm.height() - self.thumb.height()) // 2
                self.thumb.setPixmap(pm.copy(x, y, self.thumb.width(), self.thumb.height()))

        reply.finished.connect(done)

    # ---------------------------------------------------------------- downloading
    def start_download(self):
        text = self.url_edit.text().strip()
        if not looks_like_url(text):
            return
        info = self.info
        if info:
            quality = engine.Quality(self.quality_combo.currentData(), self.quality_combo.currentText())
            self.settings.setValue("quality", quality.key)   # remember the choice for next time
            url, title, playlist = info.url, info.title, info.is_playlist
        else:
            # Not looked up (yet, or it failed): go straight ahead with the default quality.
            quality = self.default_quality()
            url = title = normalize_url(text)
            playlist = False

        self._add_row(DownloadRow(self.bridge, url, title, quality, self.out_dir(), self.cookies(), playlist))

        # Reset the link bar for the next one.
        self._token += 1
        self.info = None
        self.url_edit.clear()
        self.card.hide()
        self.download_btn.setText("Download")
        self.queue_changed()

    def _add_row(self, row: DownloadRow):
        row.done.connect(lambda _r: self.queue_changed())
        row.done.connect(self._on_row_done)
        self.empty_label.hide()
        self.list_lay.insertWidget(0, row)
        self.queue_changed()

    def default_quality(self) -> engine.Quality:
        key = self.settings.value("quality", "best")
        return next((q for q in engine.default_qualities() if q.key == key), engine.BEST)

    def add_external(self, req: dict):
        """A link arrived from the browser extension: queue it straight away."""
        stream = req["mode"] == "stream"
        title = req["title"] or req["url"]
        self._add_row(DownloadRow(
            self.bridge, req["url"], title, self.default_quality(), self.out_dir(), self.cookies(),
            playlist=False, file_title=req["title"] if stream else None, headers=req["headers"],
            source="From browser · ", stream=stream))
        # Bring the window forward so the user sees it started — unless they've sent it to the tray.
        if self.isVisible():
            self.show_window()
        else:
            self._notify("Download started", title)

    def rows(self) -> list[DownloadRow]:
        return [self.list_lay.itemAt(i).widget() for i in range(self.list_lay.count())
                if isinstance(self.list_lay.itemAt(i).widget(), DownloadRow)]

    def queue_changed(self):
        """Start waiting downloads while we're under the parallel limit (oldest first)."""
        limit = int(self.settings.value("max_parallel", 3))
        rows = self.rows()
        active = sum(r.state in ("downloading", "processing") for r in rows)
        for r in reversed(rows):
            if active >= limit:
                break
            if r.state == "waiting":
                r.start()
                active += 1

    def clear_finished(self):
        for r in self.rows():
            if r.state in ("finished", "cancelled", "error"):
                r.setParent(None)
                r.deleteLater()
        if not self.rows():
            self.empty_label.show()

    def closeEvent(self, e):  # noqa: N802
        if self._quitting:
            e.accept()
            return
        if self.tray and self.settings.value("close_to_tray", True, type=bool):
            e.ignore()
            self.hide()
            if not self.settings.value("tray_hint_shown", False, type=bool):
                self.settings.setValue("tray_hint_shown", True)
                self._notify(f"{APP_NAME} is still running",
                             "Click its icon next to the clock to open it. To close it fully, "
                             "right-click the icon and choose Quit.")
            return
        e.accept() if self.quit_app() else e.ignore()


# ------------------------------------------------------------------ one copy at a time

INSTANCE = os.environ.get("VDL_INSTANCE", "VideoDownloader.App")   # tests use their own name


def tell_running_copy(command: str) -> bool:
    """Send "show" or "quit" to the copy that's already open. False when there is none."""
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE)
    if not sock.waitForConnected(500):
        return False
    if sys.platform == "win32":     # let the other copy come to the front
        try:
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
        except Exception:  # noqa: BLE001
            pass
    sock.write(command.encode())
    sock.waitForBytesWritten(1000)
    sock.waitForReadyRead(2000)     # "ok" once it has been handled
    sock.disconnectFromServer()
    return True


def hold_mutex():
    """Lets the installer and uninstaller see that the app is running. Windows drops it when we exit."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.CreateMutexW(None, False, f"{INSTANCE}.Running")


def listen_for_copies(win: "MainWindow") -> QLocalServer:
    server = QLocalServer(win)
    server.setSocketOptions(QLocalServer.UserAccessOption)     # only this Windows user

    def on_connection():
        sock = server.nextPendingConnection()

        def on_data():
            command = bytes(sock.readAll()).decode("ascii", "ignore")
            sock.write(b"ok")
            sock.flush()
            if command == "show":
                win.show_window()
            elif command == "quit":
                QTimer.singleShot(0, win.quit_app)

        sock.readyRead.connect(on_data)
        sock.disconnected.connect(sock.deleteLater)
        if sock.bytesAvailable():
            on_data()

    server.newConnection.connect(on_connection)
    server.listen(INSTANCE)
    hold_mutex()
    return server


# ------------------------------------------------------------------ theme + entry point


def apply_theme(app: QApplication):
    app.setStyle("Fusion")
    forced = os.environ.get("VDL_THEME", "").lower()   # "dark" / "light" to override the system
    dark = forced == "dark" or (forced != "light" and app.styleHints().colorScheme() == Qt.ColorScheme.Dark)
    pal = QPalette()
    if dark:
        c = dict(bg="#1c1d21", base="#25262b", alt="#2c2d33", text="#e8e8ea", muted="#9a9ba3",
                 border="#3a3b42", btn="#2e2f36", card="#232429", err_bg="#3a2326", err="#ff9a9a")
    else:
        c = dict(bg="#f4f5f7", base="#ffffff", alt="#f0f1f4", text="#1d1e22", muted="#6b6d76",
                 border="#d9dbe1", btn="#ffffff", card="#ffffff", err_bg="#fdecec", err="#b3261e")
    pal.setColor(QPalette.Window, QColor(c["bg"]))
    pal.setColor(QPalette.WindowText, QColor(c["text"]))
    pal.setColor(QPalette.Base, QColor(c["base"]))
    pal.setColor(QPalette.AlternateBase, QColor(c["alt"]))
    pal.setColor(QPalette.Text, QColor(c["text"]))
    pal.setColor(QPalette.Button, QColor(c["btn"]))
    pal.setColor(QPalette.ButtonText, QColor(c["text"]))
    pal.setColor(QPalette.Highlight, QColor(ACCENT))
    pal.setColor(QPalette.HighlightedText, QColor("white"))
    pal.setColor(QPalette.PlaceholderText, QColor(c["muted"]))
    pal.setColor(QPalette.ToolTipBase, QColor(c["base"]))
    pal.setColor(QPalette.ToolTipText, QColor(c["text"]))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(c["muted"]))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(c["muted"]))
    app.setPalette(pal)
    app.setStyleSheet(f"""
        QLineEdit#url {{ padding: 9px 10px; font-size: 11pt; border: 1px solid {c['border']};
                         border-radius: 8px; background: {c['base']}; }}
        QLineEdit#url:focus {{ border: 1px solid {ACCENT}; }}
        QPushButton {{ padding: 8px 14px; border: 1px solid {c['border']}; border-radius: 8px;
                       background: {c['btn']}; }}
        QPushButton:hover {{ border-color: {ACCENT}; }}
        QPushButton#primary {{ background: {ACCENT}; color: white; border: none; font-weight: 600;
                               padding: 9px 20px; }}
        QPushButton#primary:hover {{ background: #255bc0; }}
        QPushButton#primary:disabled {{ background: {c['border']}; color: {c['muted']}; }}
        QPushButton#small {{ padding: 4px 10px; border-radius: 6px; }}
        QPushButton#flat {{ border: none; background: transparent; color: {c['muted']}; padding: 4px 8px; }}
        QPushButton#flat:hover {{ color: {c['text']}; }}
        QFrame#card, QFrame#row {{ background: {c['card']}; border: 1px solid {c['border']};
                                   border-radius: 10px; }}
        QFrame#card QLabel, QFrame#row QLabel {{ background: transparent; border: none; }}
        QLabel#thumb {{ background: {c['alt']}; border-radius: 6px; color: {c['muted']}; }}
        QLabel#cardTitle {{ font-size: 11.5pt; font-weight: 600; }}
        QLabel#rowTitle {{ font-weight: 600; }}
        QLabel#muted {{ color: {c['muted']}; }}
        QLabel#muted[error="true"] {{ color: {c['err']}; }}
        QLabel#section {{ font-size: 11pt; font-weight: 600; }}
        QLabel#tag {{ color: {c['muted']}; border: 1px solid {c['border']}; border-radius: 4px;
                      padding: 1px 6px; font-size: 8.5pt; }}
        QLabel#errorBox {{ background: {c['err_bg']}; color: {c['err']}; border-radius: 8px; padding: 10px; }}
        QProgressBar {{ border: none; border-radius: 3px; background: {c['alt']}; }}
        QProgressBar::chunk {{ border-radius: 3px; background: {ACCENT}; }}
        QComboBox {{ padding: 5px 8px; border: 1px solid {c['border']}; border-radius: 6px;
                     background: {c['base']}; }}
        QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
    """)


def main():
    if sys.platform == "win32":  # own taskbar icon instead of python.exe's
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VideoDownloader.App")
        except Exception:  # noqa: BLE001
            pass
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    if "--quit" in sys.argv[1:]:          # used by build.ps1
        tell_running_copy("quit")
        return
    if tell_running_copy("show"):         # already open, maybe in the tray: show that one
        return
    if "--tray" in sys.argv[1:]:          # started with Windows: the tray may not be there yet
        for _ in range(60):
            if QSystemTrayIcon.isSystemTrayAvailable():
                break
            time.sleep(0.5)
    app.setQuitOnLastWindowClosed(False)  # the tray icon keeps it alive
    apply_theme(app)
    win = MainWindow()
    copies = listen_for_copies(win)
    app.commitDataRequest.connect(lambda _m: win.shut_down())   # Windows is shutting down: don't hold it up
    if "--tray" not in sys.argv[1:] or not win.tray:
        win.show()
    if "--setup" in sys.argv[1:]:         # right after installing
        QTimer.singleShot(400, lambda: win.open_extension_guide(first_time=True))
    code = app.exec()
    if win._restart_args is not None:
        copies.close()                    # so the new copy doesn't think this one is still open
        startup.start_again(*win._restart_args)
    sys.exit(code)
