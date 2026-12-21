"""Windows integration: start at sign-in, find browsers, restart the app."""
from __future__ import annotations

import os
import subprocess
import sys
import winreg

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "VideoDownloader"       # the installer writes the same value


def app_command(*args: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py"), *args]


def starts_with_windows() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return bool(winreg.QueryValueEx(k, RUN_NAME)[0])
    except OSError:
        return False


def set_start_with_windows(on: bool):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(app_command("--tray")))
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except OSError:
                pass


def start_again(*args: str):
    subprocess.Popen(app_command(*args), close_fds=True,
                     env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})


# id, name, address of its extensions page, exe, usual place
_BROWSERS = [
    ("chrome", "Google Chrome", "chrome://extensions", "chrome.exe", r"Google\Chrome\Application"),
    ("brave", "Brave", "brave://extensions", "brave.exe", r"BraveSoftware\Brave-Browser\Application"),
    ("edge", "Microsoft Edge", "edge://extensions", "msedge.exe", r"Microsoft\Edge\Application"),
]


def _find(exe: str, folder: str) -> str | None:
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            path = winreg.QueryValue(root, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe}").strip('"')
            if os.path.isfile(path):
                return path
        except OSError:
            pass
    for base in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        path = os.path.join(os.environ.get(base, ""), folder, exe)
        if os.path.isfile(path):
            return path
    return None


def installed_browsers() -> list[tuple[str, str, str, str]]:
    """(id, name, extensions page, exe path) for each browser the extension works in."""
    return [(i, n, page, path) for i, n, page, exe, folder in _BROWSERS if (path := _find(exe, folder))]
