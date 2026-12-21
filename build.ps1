# Builds the app, and with -Installer also the one-file installer.
#   powershell -ExecutionPolicy Bypass -File build.ps1              -> dist\VideoDownloader\VideoDownloader.exe
#   powershell -ExecutionPolicy Bypass -File build.ps1 -Installer   -> also installer\VideoDownloader-Setup-<version>.exe
param([switch]$Installer)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$py = ".\.venv\Scripts\python.exe"
$app = "$PSScriptRoot\dist\VideoDownloader"

# The files of a running copy can't be replaced. Copies installed elsewhere are left alone.
$open = Get-Process VideoDownloader -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$app\*" }
if ($open) {
    Write-Host "Closing the open copy..."
    Start-Process "$app\VideoDownloader.exe" "--quit" -Wait
    $open | Wait-Process -Timeout 60
}

if (-not (Test-Path $py)) {
    python -m venv .venv
    & $py -m pip install --upgrade pip
}
& $py -m pip install -q --disable-pip-version-check -r requirements.txt pyinstaller pillow
& $py -m pip install -q --disable-pip-version-check -U "yt-dlp[default,curl-cffi]"     # newest engine built in
if ($LASTEXITCODE) { throw "pip failed" }

# App icon (drawn by the app itself)
New-Item -ItemType Directory -Force assets | Out-Null
$env:QT_QPA_PLATFORM = "offscreen"
& $py -c "from PySide6.QtWidgets import QApplication; app=QApplication([]); from vdl.gui import make_icon; make_icon(256).save('assets/icon.png'); from PIL import Image; Image.open('assets/icon.png').save('assets/icon.ico', sizes=[(s,s) for s in (16,24,32,48,64,128,256)])"
if ($LASTEXITCODE) { throw "The app can't be loaded, so there is no point in building it" }
Remove-Item Env:QT_QPA_PLATFORM

# Leave out big Qt modules the app doesn't use (~200 MB saved)
$exclude = "QtWebEngineCore","QtWebEngineWidgets","QtWebEngineQuick","QtWebChannel","QtPdf","QtPdfWidgets",
           "Qt3DCore","Qt3DRender","QtQuick","QtQuick3D","QtQml","QtQuickWidgets","QtCharts","QtDataVisualization",
           "QtGraphs","QtMultimedia","QtMultimediaWidgets","QtLocation","QtPositioning","QtSensors","QtSerialPort",
           "QtBluetooth","QtNfc","QtSql","QtTest","QtDesigner","QtHelp","QtOpenGL","QtOpenGLWidgets","QtSvgWidgets",
           "QtTextToSpeech","QtRemoteObjects","QtScxml","QtSpatialAudio","QtHttpServer","QtWebSockets"
$options = @($exclude | ForEach-Object { "--exclude-module"; "PySide6.$_" })

# The app updates yt-dlp by itself later on. A future yt-dlp may use parts of Python that today's doesn't,
# so the whole standard library and yt-dlp's helper packages go in, not just what is used now.
$std = & $py -c "import sys,importlib.util as u; skip={'tkinter','turtle','turtledemo','idlelib','test','antigravity','this','lib2to3','ensurepip','venv','_pyrepl','pydoc_data'}; [print(('P ' if (s.submodule_search_locations) else 'M ')+n) for n in sorted(sys.stdlib_module_names) if n not in skip and not n.startswith('_') and (s:=u.find_spec(n))]"
foreach ($line in $std) {
    $kind, $name = $line -split " "
    if ($kind -eq "P") { $options += "--collect-submodules", $name } else { $options += "--hidden-import", $name }
}
$options += "--exclude-module", "Cryptodome.SelfTest"
foreach ($name in "curl_cffi","requests","urllib3","websockets","certifi","mutagen","Cryptodome") {
    $options += "--collect-submodules", $name
}

# Built beside dist and then copied over, so the extension folder a browser has loaded never disappears.
& $py -m PyInstaller --noconfirm --clean --windowed --log-level WARN --name VideoDownloader --distpath build\out `
    --copy-metadata yt-dlp --icon assets/icon.ico @options main.py
if ($LASTEXITCODE) { throw "PyInstaller failed" }
Copy-Item -Recurse -Force extension build\out\VideoDownloader\extension
robocopy build\out\VideoDownloader $app /MIR /NFL /NDL /NJH /NJS /NP /R:3 /W:1 | Out-Null
if ($LASTEXITCODE -ge 8) { throw "copying to dist failed" }

$size = (Get-ChildItem -Recurse $app | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("Built dist\VideoDownloader\VideoDownloader.exe  ({0:N0} MB folder)" -f $size)

if (-not $Installer) { exit 0 }

# ---------------------------------------------------------------- installer
function Find-Tool($name, $hint) {
    $cmd = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $cmd) { throw "$name not found. $hint" }
    $file = Get-Item -LiteralPath $cmd.Source
    if ($file.LinkType) { $file = Get-Item -LiteralPath (@($file.Target)[0]) }     # winget puts links on PATH
    $file.FullName
}
$ffmpeg = Find-Tool "ffmpeg.exe" "Install it with: winget install Gyan.FFmpeg"
$node = Find-Tool "node.exe" "Install it with: winget install OpenJS.NodeJS.LTS"
$license = Join-Path (Split-Path (Split-Path $ffmpeg)) "LICENSE"
$iscc = "Inno Setup 7","Inno Setup 6" | ForEach-Object { "$env:ProgramFiles\$_\ISCC.exe"; "${env:ProgramFiles(x86)}\$_\ISCC.exe"; "$env:LOCALAPPDATA\Programs\$_\ISCC.exe" } |
        Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup not found. Install it with: winget install JRSoftware.InnoSetup" }
$version = & $py -c "import vdl; print(vdl.__version__)"
& $iscc /Q "/DAppVer=$version" "/DAppDir=$app" "/DFFmpegDir=$(Split-Path $ffmpeg)" "/DFFmpegLicense=$license" "/DNodeExe=$node" installer.iss
if ($LASTEXITCODE) { throw "Inno Setup failed" }
$setup = Get-Item "installer\VideoDownloader-Setup-$version.exe"
Write-Host ("Built {0}  ({1:N0} MB)" -f $setup.FullName, ($setup.Length / 1MB))

# The files for a GitHub release. install.ps1 and the README link to these names, so they carry no version.
$release = "$PSScriptRoot\installer\release"
New-Item -ItemType Directory -Force $release | Out-Null
Copy-Item -LiteralPath $setup.FullName "$release\VideoDownloader-Setup.exe" -Force
$hash = (Get-FileHash "$release\VideoDownloader-Setup.exe" -Algorithm SHA256).Hash.ToLower()
[IO.File]::WriteAllText("$release\VideoDownloader-Setup.exe.sha256", "$hash  VideoDownloader-Setup.exe`n")
& $py -c "import os, sys, zipfile; z = zipfile.ZipFile(sys.argv[1], 'w', zipfile.ZIP_DEFLATED); [z.write(os.path.join(d, f), os.path.join('VideoDownloader-Extension', os.path.relpath(os.path.join(d, f), 'extension'))) for d, _, fs in os.walk('extension') for f in fs]; z.close()" "$release\VideoDownloader-Extension.zip"
if ($LASTEXITCODE) { throw "packing the extension failed" }
Write-Host "Release files are in $release"
