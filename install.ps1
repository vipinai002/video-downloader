# Installs Video Downloader for the current user. No administrator rights needed.
#   irm https://raw.githubusercontent.com/vipinai002/video-downloader/main/install.ps1 | iex
# Downloads the installer from this project's latest GitHub release, checks its SHA-256, runs it quietly
# and opens the app with the guide for adding the browser extension.

function Install-VideoDownloader {
    $ErrorActionPreference = "Stop"
    $ProgressPreference = "SilentlyContinue"          # the progress bar makes downloads very slow in Windows PowerShell
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $release = "https://github.com/vipinai002/video-downloader/releases/latest/download"
    $command = "irm https://raw.githubusercontent.com/vipinai002/video-downloader/main/install.ps1 | iex"

    if (-not [Environment]::Is64BitOperatingSystem -or [Environment]::OSVersion.Version.Build -lt 17763) {
        throw "Video Downloader needs 64-bit Windows 10 (version 1809 or newer) or Windows 11."
    }

    # Programs started by some Microsoft Store apps get a private copy of the user's folders and Start menu, so an
    # app installed from there would be invisible to the rest of Windows. Make a folder and see where it really lands.
    if (-not ("VdlPath" -as [type])) {
        Add-Type -TypeDefinition @'
using System; using System.IO; using System.Runtime.InteropServices; using System.Text; using Microsoft.Win32.SafeHandles;
public static class VdlPath {
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    static extern uint GetFinalPathNameByHandle(SafeFileHandle file, StringBuilder path, uint size, uint flags);
    public static string Real(string path) {
        using (var f = new FileStream(path, FileMode.Create)) {
            var s = new StringBuilder(2000);
            GetFinalPathNameByHandle(f.SafeFileHandle, s, 2000, 0);
            return s.ToString();
        }
    }
}
'@
    }
    $probe = Join-Path $env:LOCALAPPDATA ("VideoDownloader-check-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory $probe | Out-Null
    try { $real = [VdlPath]::Real((Join-Path $probe "check.txt")) } finally { Remove-Item -LiteralPath $probe -Recurse -Force }
    if ($real -match "\\Packages\\[^\\]+\\LocalCache\\") {
        throw "This window belongs to a Microsoft Store app, where a new program would be hidden from Windows. Nothing was installed. Press Win+R, type powershell, press Enter, and run this there:  $command"
    }

    $folder = Join-Path ([IO.Path]::GetTempPath()) ("VideoDownloader-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory $folder | Out-Null
    try {
        $setup = Join-Path $folder "VideoDownloader-Setup.exe"
        Write-Host "Downloading Video Downloader (about 130 MB)..."
        Invoke-WebRequest "$release/VideoDownloader-Setup.exe" -OutFile $setup -UseBasicParsing
        Invoke-WebRequest "$release/VideoDownloader-Setup.exe.sha256" -OutFile "$setup.sha256" -UseBasicParsing
        $expected = ((Get-Content "$setup.sha256" -Raw).Trim() -split "\s+")[0]
        if ((Get-FileHash $setup -Algorithm SHA256).Hash -ne $expected) {
            throw "The download is damaged (its checksum doesn't match). Nothing was installed. Please try again."
        }
        Write-Host "Installing..."
        $run = Start-Process $setup "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART" -Wait -PassThru
        if ($run.ExitCode) {
            throw "The installer stopped with code $($run.ExitCode). If Video Downloader is open, quit it (right-click its icon next to the clock) and try again."
        }
    } finally {
        Remove-Item -LiteralPath $folder -Recurse -Force -ErrorAction SilentlyContinue
    }

    $app = Join-Path $env:LOCALAPPDATA "Programs\Video Downloader\VideoDownloader.exe"
    if (-not (Test-Path -LiteralPath $app)) { throw "The installer finished, but the app isn't at $app." }
    Start-Process $app "--setup"
    Write-Host ""
    Write-Host "Installed: $app"
    Write-Host "One step left: in the window that just opened, press 'Set up' next to your browser and follow the four steps."
}

Install-VideoDownloader
