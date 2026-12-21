# Video Downloader

A free video downloader for Windows. Paste a link, press **Download**.

It knows YouTube, Vimeo, X, Instagram, Facebook, TikTok, Reddit, news sites and about 1,800 others, thanks to
[yt-dlp](https://github.com/yt-dlp/yt-dlp). For every other site there is a browser extension for Chrome, Brave and
Edge that catches the video while it plays.

**[⬇ Download the installer](https://github.com/vipinai002/video-downloader/releases/latest/download/VideoDownloader-Setup.exe)**
· Windows 10 or 11, 64-bit · about 130 MB · no administrator password · no ads, no account, no tracking

<p>
  <img src="docs/app.png" alt="The app with a video ready to download" width="540">
  <img src="docs/extension.png" alt="The browser extension on a YouTube page" width="300">
</p>

## Install

### The normal way

1. Download and run **[VideoDownloader-Setup.exe](https://github.com/vipinai002/video-downloader/releases/latest/download/VideoDownloader-Setup.exe)**.
   Everything it needs is inside.
2. The app opens with a guide. Press **Set up** next to your browser and follow the four steps (about a minute).
   It shows **Connected ✓** when it's done.

**"Windows protected your PC"?** The installer isn't signed with a paid certificate, so Windows doesn't know it yet.
Click *More info* → *Run anyway*. You can compare the file with the `.sha256` file on the
[release page](https://github.com/vipinai002/video-downloader/releases/latest) first.

### With one command

Press Win+R, type `powershell`, press Enter, and paste:

```powershell
irm https://raw.githubusercontent.com/vipinai002/video-downloader/main/install.ps1 | iex
```

It downloads the installer, checks it, installs it and opens the guide. You can [read the script](install.ps1) first.

### With Claude Code or Codex

Paste this into [Claude Code](https://claude.com/claude-code), [Codex](https://openai.com/codex/) or another AI agent that
can run commands on your PC:

```text
Install Video Downloader on this PC from https://github.com/vipinai002/video-downloader
Read AGENTS.md in that repository first and follow its "Installing it for the user" section.
Then guide me through adding the browser extension, one step at a time.
```

The ChatGPT or Claude website can't install programs, but it can talk you through the steps if you paste the same text.

### Why isn't the extension added automatically?

Chrome, Brave and Edge only let programs add extensions that are in their web store. So whichever way you install, those
few clicks in the guide are yours.

## Use the app

1. Copy a video link and switch to the app. It fills the link in and looks it up.
2. Pick a quality and press **Download**.

- Up to three downloads run at once. Failed or cancelled ones continue where they stopped.
- **The X button** hides the app next to the clock and downloads go on. To close it, right-click the icon → **Quit**.
- **Settings:** quality, cookies from a browser for videos that need you to be signed in, speed, start with Windows.

## Use the extension

Open the page → press play → click the extension's icon → **Download** next to the *best match*.

- **It works without the app** and joins streams into an MP4 inside the browser.
- YouTube, Vimeo, X, Instagram and similar sites need the app: press **Send to app**.
- If an advert plays first, let it finish so the real video has loaded.
- **Settings (⚙):** where to save, the quality, and whether the browser or the app does the download.
- Brave has the "any folder" option switched off. Turn on `brave://flags/#file-system-access-api` to use it.

Only want the extension? Get `VideoDownloader-Extension.zip` from the
[release page](https://github.com/vipinai002/video-downloader/releases/latest), unpack it somewhere it can stay, and load that
folder with **Load unpacked** on the browser's extensions page (switch on *Developer mode* there first).

## Update and remove

- **Download engine:** sites change often, so the app checks for a new yt-dlp once a day, tests it and uses it from the
  next start. If a new one doesn't work, it goes back to the one it came with.
- **The app itself:** run the newest installer. Then press ⟳ on the Video Downloader card on your browser's extensions page.
- **Remove:** Windows Settings → Apps → Video Downloader, and **Remove** on the extension's card. Your videos are kept.

## What it can't do

- Copy-protected (DRM) videos such as Netflix, Prime Video or Disney+, and live streams.
- Sites that your internet provider or the site itself blocks for you.

## Privacy

Nothing is collected and there is no account. The app connects to the sites you download from and, once a day, to
[PyPI](https://pypi.org/project/yt-dlp/) to look for a new yt-dlp. The app and the extension talk to each other only on
your own PC (`127.0.0.1:47815`), and the app only accepts requests from browser extensions.

## Use it responsibly

Download only what you're allowed to: your own videos, freely licensed ones, or where the law or the owner permits it.
You're responsible for following copyright law and each site's terms. This project isn't connected to any of the sites
it works with.

## For developers

You need Python 3.12+, ffmpeg and Node.js on PATH, and [Inno Setup](https://jrsoftware.org/isinfo.php) for the installer.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py                                    # run from source
powershell -ExecutionPolicy Bypass -File build.ps1 -Installer         # build the app and the installer
```

```
main.py                  entry point (+ --selftest, --engine-check, --tray, --setup, --quit)
vdl/engine.py            wraps yt-dlp (analyze, quality presets, progress, cancel, recovery)
vdl/parallel.py          multi-connection downloads
vdl/update.py            keeps yt-dlp up to date
vdl/gui.py               the window, tray icon, settings
vdl/extension_guide.py   guided extension setup
vdl/startup.py           start with Windows, finding browsers
vdl/link_server.py       local endpoint the extension talks to
extension/               sniff.js detection rules, engine.js + hls.js downloader, jobs.js, popup, options
installer.iss            the installer
install.ps1              the one-command install
AGENTS.md, CLAUDE.md     instructions for AI coding agents
```

Found a site that doesn't work? [Open an issue](https://github.com/vipinai002/video-downloader/issues) with the page's link and
the message you got.

## Licence

[GPL-3.0](LICENSE): free to use, share and change, as long as changed versions stay open under the same licence.
The projects it is built on are listed in [THIRD-PARTY.txt](THIRD-PARTY.txt).
