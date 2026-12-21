"""Guides through adding the browser extension, and shows when it has connected.

Browsers don't let any program add an extension by itself, or even open their extensions page, unless the
extension is in their web store. So everything up to those few clicks is prepared here."""
from __future__ import annotations

import json
import os
import subprocess

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from . import engine, startup


def extension_dir() -> str:
    return os.path.join(engine.app_dir(), "extension")


def extension_version() -> str:
    """Version of the extension folder that came with this copy of the app."""
    try:
        with open(os.path.join(extension_dir(), "manifest.json"), encoding="utf-8") as f:
            return str(json.load(f)["version"])
    except (OSError, ValueError, KeyError):
        return ""


class ExtensionDialog(QDialog):
    def __init__(self, win, first_time: bool = False):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Set up the browser extension")
        self.setFixedWidth(620)
        self.folder = extension_dir()
        self.browsers = startup.installed_browsers()
        self.browser = None                     # the one being set up now

        intro = QLabel(("<b>Video Downloader is installed.</b> One thing is left: adding its button to your "
                        "browser. " if first_time else "") +
                       "The extension catches the video a page is playing and downloads it. "
                       "Browsers only let you add it yourself. It takes about a minute, once per browser.")
        intro.setWordWrap(True)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.addWidget(intro)

        self.rows = {}
        for b in self.browsers:
            state = QLabel()
            button = QPushButton("Set up")
            button.clicked.connect(lambda _=False, b=b: self.start(b))
            name = QLabel(f"<b>{b[1]}</b>")
            name.setFixedWidth(140)
            card = QFrame()
            card.setObjectName("card")
            line = QHBoxLayout(card)
            line.addWidget(name)
            line.addWidget(state, 1)
            line.addWidget(button)
            lay.addWidget(card)
            self.rows[b[0]] = (state, button)
        if not self.browsers:
            lay.addWidget(QLabel("Chrome, Brave or Edge wasn't found on this PC."))

        # --- steps for the chosen browser
        self.steps = QFrame()
        self.steps.setObjectName("card")
        grid = QVBoxLayout(self.steps)
        grid.setSpacing(12)
        self.address_btn = QPushButton("Copy")
        self.address_btn.clicked.connect(lambda: self._copy(self.browser[2], self.address_btn))
        self.folder_btn = QPushButton("Copy")
        self.folder_btn.clicked.connect(lambda: self._copy(self.folder, self.folder_btn))
        self.step_labels = []
        for button in (self.address_btn, None, self.folder_btn, None):
            label = QLabel()
            label.setWordWrap(True)
            label.setTextFormat(Qt.RichText)
            line = QHBoxLayout()
            line.addWidget(label, 1)
            if button:
                button.setFixedWidth(100)
                line.addWidget(button, 0, Qt.AlignTop)
            grid.addLayout(line)
            self.step_labels.append(label)
        self.steps.hide()
        lay.addWidget(self.steps)

        self.status = QLabel()
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.close_btn = QPushButton("Do this later" if first_time else "Close")
        self.close_btn.clicked.connect(self.accept)
        end = QHBoxLayout()
        end.addStretch(1)
        end.addWidget(self.close_btn)
        lay.addLayout(end)

        win.bridge.hello.connect(self.refresh)
        self.refresh()
        if not os.path.isdir(self.folder):
            self.status.setText("⚠ The extension folder is missing. Run the installer again.")
        elif win.link_server.error:
            self.status.setText(f"⚠ {win.link_server.error}")

    def _copy(self, text: str, button: QPushButton):
        QGuiApplication.clipboard().setText(text)
        self.win._last_clipboard = text         # it isn't a video link
        for b in (self.address_btn, self.folder_btn):
            b.setText("Copied ✓" if b is button else "Copy")

    def start(self, browser):
        self.browser = browser
        key, name, page, exe = browser
        where = "on the left" if key == "edge" else "top-right"
        folder = self.folder.replace("\\", "\\\u200b")      # lets the long path wrap
        texts = (
            f"<b>1.</b> In {name}, click the address bar, press <b>Ctrl+V</b>, then <b>Enter</b>.<br>"
            f"Already copied: <code>{page}</code>",
            f"<b>2.</b> Turn on <b>Developer mode</b> ({where} on that page).",
            "<b>3.</b> Press <b>Copy</b> here, then <b>Load unpacked</b> in the browser. In the window that "
            f"opens press <b>Ctrl+V</b>, then <b>Select Folder</b>.<br><code>{folder}</code>",
            "<b>4.</b> Click the puzzle-piece icon in the toolbar and <b>pin</b> Video Downloader. "
            "If that page also shows an older Video Downloader card, remove the older one.")
        for label, text in zip(self.step_labels, texts):
            label.setText(text)
        self.steps.show()
        self._copy(page, self.address_btn)
        self.status.setText(f"Waiting for {name}. This changes by itself once the extension is added.")
        try:
            self._open(exe)
        except OSError:
            self.status.setText(f"{name} couldn't be opened. Open it yourself, then follow the steps.")
        self.adjustSize()

    @staticmethod
    def _open(exe: str):
        subprocess.Popen([exe, "about:blank"], close_fds=True)

    def refresh(self, hello: dict | None = None):
        latest = extension_version()
        for key, (state, button) in self.rows.items():
            version = str(self.win.settings.value(f"extension/{key}", "") or "")
            ready = bool(version) and version == latest
            state.setText("Not added yet" if not version else "Connected ✓" if ready else
                          f"Older version {version}. Press ⟳ on its card to update it.")
            state.setStyleSheet("color: #2e9e4f; font-weight: 600" if ready else "")
            button.setText("Set up again" if version else "Set up")
        if hello and self.browser and self.browser[0] == hello["browser"] and hello["version"] == latest:
            self.steps.hide()
            self.status.setText(f"✓ {self.browser[1]} is ready. On any page: press play, click the extension's "
                                "icon, then press Download.")
            self.close_btn.setText("Done")
            self.browser = None
            self.adjustSize()
