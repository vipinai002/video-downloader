# Instructions for AI coding agents

Video Downloader is a Windows app (Python, PySide6, yt-dlp) with a browser extension (Manifest V3).
Read the part that matches what the user asked for. People who ask to "install" or "set up" this project want the
finished app, not a development environment.

## Installing it for the user

Windows 10 (1809+) or 11, 64-bit. On macOS or Linux, say that it only supports Windows and stop.

1. Tell the user what will happen: about 130 MB is downloaded from this repository's latest release and installed for
   their Windows account only, with Start menu and desktop shortcuts, and it starts with Windows (they can switch that
   off in the app's Settings).
2. Run this in PowerShell:

   ```powershell
   irm https://raw.githubusercontent.com/vipinai002/video-downloader/main/install.ps1 | iex
   ```

   If it says that the window belongs to a Microsoft Store app, nothing was installed. Don't work around it: ask the user to press Win+R, type
   `powershell`, press Enter and paste the same command there.
3. Check the result:

   ```powershell
   Test-Path "$env:LOCALAPPDATA\Programs\Video Downloader\VideoDownloader.exe"
   (Invoke-WebRequest http://127.0.0.1:47815/ping -UseBasicParsing).Content     # the running app answers with its version
   ```

4. **The browser extension has to be added by the user.** Chrome, Brave and Edge don't let programs add an extension
   that isn't in their web store. Don't edit browser profiles, policies or shortcuts to get around that. The app
   has opened a guide; walk the user through it, once for each browser:
   1. Press **Set up** next to the browser in the app's guide (if it is closed: the **Browser extension** button).
   2. In the browser, open `chrome://extensions` (`brave://extensions`, `edge://extensions`).
   3. Switch on **Developer mode**.
   4. Press **Load unpacked** and choose `%LOCALAPPDATA%\Programs\Video Downloader\extension`.

   The guide shows **Connected ✓** when it worked. Don't report the setup as finished before that.

**Updating:** run the same command again, then have the user press ⟳ on the extension's card in each browser.
**Removing:** Windows Settings → Apps → Video Downloader, then **Remove** on the extension's card. Downloaded videos stay.

### If something is wrong

| Problem | What to do |
|---|---|
| "Windows protected your PC" | Only appears for an installer downloaded with a browser. It isn't signed with a paid certificate. The user decides: *More info → Run anyway*. |
| The installer stops with a code | The app is probably open. The user right-clicks its icon next to the clock → **Quit**, then try again. |
| Extension says "App not open" | Start Video Downloader. Port 47815 must be free. |
| A link fails in the app | Open the page, play the video and use the extension. The app also fetches a newer download engine once a day; restart it when it says one is ready. |
| DRM (Netflix, Prime…) or live video | Not supported. Don't try to get around copy protection. |

## Working on the code

- Needs Python 3.12+ (built and tested with 3.14), plus ffmpeg and Node.js on PATH.
- Run from source:

  ```powershell
  python -m venv .venv
  .\.venv\Scripts\python.exe -m pip install -r requirements.txt
  .\.venv\Scripts\python.exe main.py
  ```

- Build the app: `powershell -ExecutionPolicy Bypass -File build.ps1`. With `-Installer` it also makes the installer and
  the files for a release (needs Inno Setup: `winget install JRSoftware.InnoSetup`).
- `README.md` lists what each file does.
- Load the extension from `extension/` with **Load unpacked**. It is plain JavaScript, with no build step.
- The version is in `vdl/__init__.py` and `extension/manifest.json`. Keep them the same.
- Keep PySide6_Essentials and shiboken6 pinned. Upgrading them in place breaks the virtual environment.
- User-facing text is short, plain English that says what to do next.
- Not wanted: getting around DRM, CAPTCHAs, paywalls or site blocks.
