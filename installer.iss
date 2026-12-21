; Video Downloader installer (Inno Setup). Built by build.ps1 -Installer, which passes these in:
;   AppVer, AppDir (built app), FFmpegDir (ffmpeg.exe, ffprobe.exe), FFmpegLicense, NodeExe
; Installs for the current user only, so Windows never asks for an administrator password.

[Setup]
AppId={{7E0B6A53-7C1B-4F0E-9C43-52C5B9C0D7A1}
AppName=Video Downloader
AppVersion={#AppVer}
AppPublisher=Video Downloader
AppPublisherURL=https://github.com/vipinai002/video-downloader
AppUpdatesURL=https://github.com/vipinai002/video-downloader/releases/latest
VersionInfoVersion={#AppVer}
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\Video Downloader
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=installer
OutputBaseFilename=VideoDownloader-Setup-{#AppVer}
SetupIconFile=assets\icon.ico
UninstallDisplayIcon={app}\VideoDownloader.exe
UninstallDisplayName=Video Downloader
WizardStyle=modern
; ffmpeg.exe and ffprobe.exe are nearly the same file: a dictionary bigger than one of them stores both as one
Compression=lzma2/max
SolidCompression=yes
LZMADictionarySize=262144
LZMAUseSeparateProcess=yes
CloseApplications=no
SetupLogging=yes

[Tasks]
Name: desktop; Description: "Put a shortcut on the desktop"
Name: autostart; Description: "Start with Windows, next to the clock (recommended: the browser extension can then always reach it)"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#AppDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#FFmpegDir}\ffmpeg.exe"; DestDir: "{app}\bin"; Flags: ignoreversion
Source: "{#FFmpegDir}\ffprobe.exe"; DestDir: "{app}\bin"; Flags: ignoreversion
Source: "{#NodeExe}"; DestDir: "{app}\bin"; DestName: "node.exe"; Flags: ignoreversion
Source: "{#FFmpegLicense}"; DestDir: "{app}\licenses"; DestName: "ffmpeg-LICENSE.txt"; Flags: ignoreversion
Source: "THIRD-PARTY.txt"; DestDir: "{app}\licenses"; Flags: ignoreversion
Source: "LICENSE"; DestDir: "{app}\licenses"; DestName: "LICENSE.txt"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Video Downloader"; Filename: "{app}\VideoDownloader.exe"
Name: "{autodesktop}\Video Downloader"; Filename: "{app}\VideoDownloader.exe"; Tasks: desktop

[Registry]
; The same value the app's own "Start with Windows" setting uses
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "VideoDownloader"; ValueData: """{app}\VideoDownloader.exe"" --tray"; Tasks: autostart

[Run]
Filename: "{app}\VideoDownloader.exe"; Parameters: "--setup"; Description: "Open Video Downloader and set up the browser extension"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\VideoDownloader\engine"
Type: dirifempty; Name: "{localappdata}\VideoDownloader"
Type: filesandordirs; Name: "{app}\_internal"
Type: dirifempty; Name: "{app}"

[Code]
const
  Running = 'VideoDownloader.App.Running';

{ Ask a running copy to close (it asks the user first if something is still downloading). }
function CloseApp(): Boolean;
var
  Code, I: Integer;
begin
  if CheckForMutexes(Running) and FileExists(ExpandConstant('{app}\VideoDownloader.exe')) then
  begin
    Exec(ExpandConstant('{app}\VideoDownloader.exe'), '--quit', '', SW_SHOWNORMAL, ewWaitUntilTerminated, Code);
    for I := 1 to 60 do
    begin
      if not CheckForMutexes(Running) then
        break;
      Sleep(500);
    end;
    Sleep(500);
  end;
  Result := not CheckForMutexes(Running);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not CloseApp() then
    Result := 'Video Downloader is still open. Right-click its icon next to the clock, choose Quit, then try again.';
end;

function InitializeUninstall(): Boolean;
begin
  Result := CloseApp();
  if not Result then
    SuppressibleMsgBox('Video Downloader is still open. Right-click its icon next to the clock, choose Quit, then uninstall again.',
      mbInformation, MB_OK, IDOK);
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step = usPostUninstall then
  begin
    RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'VideoDownloader');
    SuppressibleMsgBox('Video Downloader was removed. Your downloaded videos were kept.' + #13#10#13#10 +
      'To remove its button from your browser too, open the browser''s extensions page and press Remove on the Video Downloader card.',
      mbInformation, MB_OK, IDOK);
  end;
end;
