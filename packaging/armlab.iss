; Setup program of the ArmLab desktop app (per user, no admin rights).
; Built twice by packaging/build_desktop.py:
;   ArmLab-Update-<n>.exe      for the app's own updates; the same file is ArmLab-Setup.exe, the
;                              normal download. Fetches WebView2 from Microsoft if it is missing.
;   ArmLab-Setup-Offline.exe   /DWebView2=<file>: includes Microsoft's WebView2 installer
; Parameters the app passes: /UPDATE=1 (wait for ArmLab to close, start it again afterwards) and
; /MUTEX=<name>. Inno's own AppMutex is not used: in a silent run it aborts instead of waiting.

#define Exe "ArmLabApp.exe"

[Setup]
AppId={{6E0B7D0E-5B0C-4E0B-9C53-0D4B5E6A7C11}
AppName=ArmLab Desktop
AppVersion={#AppVersion}
AppVerName=ArmLab Desktop
VersionInfoVersion={#AppVersion}
AppPublisher=ArmLab
AppPublisherURL=https://github.com/HaiderAli3D/armlab
DefaultDirName={localappdata}\Programs\ArmLab
DisableProgramGroupPage=yes
DisableDirPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
CloseApplications=no
RestartApplications=no
SetupIconFile=..\installer\setup\armlab.ico
UninstallDisplayIcon={app}\{#Exe}
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
OutputDir=..\dist
OutputBaseFilename={#OutName}

[Tasks]
Name: desktopicon; Description: "Add ArmLab Desktop to the desktop"

[Files]
Source: "..\build\dist\ArmLabApp\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
#ifdef WebView2
Source: "{#WebView2}"; DestDir: "{tmp}"; DestName: "webview2.exe"; Flags: deleteafterinstall nocompression; Check: NeedsWebView2
#endif

[Icons]
Name: "{autoprograms}\ArmLab Desktop"; Filename: "{app}\{#Exe}"; AppUserModelID: "ArmLab.Desktop"
Name: "{autodesktop}\ArmLab Desktop"; Filename: "{app}\{#Exe}"; AppUserModelID: "ArmLab.Desktop"; Tasks: desktopicon

[Run]
Filename: "{tmp}\webview2.exe"; Parameters: "/silent /install"; StatusMsg: "Installing Microsoft Edge WebView2..."; Check: NeedsWebView2
Filename: "{app}\{#Exe}"; Description: "Start ArmLab"; Flags: nowait postinstall skipifsilent
Filename: "{app}\{#Exe}"; Flags: nowait; Check: IsUpdate

[Code]
var
  Preparing, Installing, Installed: Boolean;

function IsUpdate: Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

function Running: Boolean;
begin
  Result := CheckForMutexes(ExpandConstant('{param:MUTEX|ArmLabDesktopMutex}'));
end;

function HasVersion(Root: Integer; Key: String): Boolean;
var
  V: String;
begin
  Result := RegQueryStringValue(Root, Key + '\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', V)
    and (V <> '') and (V <> '0.0.0.0');
end;

function NeedsWebView2: Boolean;
begin
  Result := not (HasVersion(HKLM32, 'SOFTWARE') or HasVersion(HKLM64, 'SOFTWARE') or HasVersion(HKCU, 'Software'));
end;

function WaitClosed(Seconds: Integer): Boolean;
var
  I: Integer;
begin
  for I := 1 to Seconds * 5 do
  begin
    if not Running then break;
    Sleep(200);
  end;
  Result := not Running;
  if Result then Sleep(500);      { let Windows release the files }
end;

function InitializeSetup: Boolean;
begin
  if IsUpdate then
  begin
    Result := WaitClosed(90);
    if not Result then
      MsgBox('ArmLab did not close, so it was not updated. Close it and try again.', mbError, MB_OK);
    exit;
  end;
  Result := True;
  while not WaitClosed(1) do
    if SuppressibleMsgBox('ArmLab is running. Close it, then press Retry.', mbInformation, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then
    begin
      Result := False;
      exit;
    end;
end;

{ The old program is set aside, not overwritten: files it no longer has disappear, and a failed
  installation can put it back. }
function Old(Name: String): String;
begin
  Result := ExpandConstant('{app}\') + Name + '.old';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Dir: String;
begin
  Result := '';
  Preparing := True;
#ifndef WebView2
  if NeedsWebView2 then
  try
    { Microsoft's "Evergreen Bootstrapper" (2 MB, downloads the rest) }
    DownloadTemporaryFile('https://go.microsoft.com/fwlink/p/?LinkId=2124703', 'webview2.exe', '', nil);
  except
    Result := 'This computer needs Microsoft Edge WebView2, and it could not be downloaded.' + #13#10
      + 'Connect to the internet and try again, or use ArmLab-Setup-Offline.exe.';
    exit;
  end;
#endif
  Dir := ExpandConstant('{app}\');
  { an earlier setup was cut off half way: start from the version it had set aside }
  if DirExists(Old('_internal')) and not DirExists(Dir + '_internal') then
  begin
    RenameFile(Old('_internal'), Dir + '_internal');
    if FileExists(Old('{#Exe}')) then
    begin
      DeleteFile(Dir + '{#Exe}');
      RenameFile(Old('{#Exe}'), Dir + '{#Exe}');
    end;
  end;
  if not FileExists(Dir + '{#Exe}') then exit;
  DelTree(Old('_internal'), True, True, True);
  DeleteFile(Old('{#Exe}'));
  if DirExists(Dir + '_internal') and not RenameFile(Dir + '_internal', Old('_internal')) then
    Result := 'ArmLab''s files are in use. Close ArmLab and try again.'
  else
  begin
    Installing := True;
    if not RenameFile(Dir + '{#Exe}', Old('{#Exe}')) then
      Result := 'ArmLab''s files are in use. Close ArmLab and try again.';
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    Installed := True;
    DelTree(Old('_internal'), True, True, True);
    DeleteFile(Old('{#Exe}'));
  end;
end;

procedure DeinitializeSetup;
var
  Dir: String;
  Code: Integer;
begin
  if Installed or not Preparing then exit;
  Dir := ExpandConstant('{app}\');
  if Installing then
  begin
    if DirExists(Old('_internal')) then
    begin
      DelTree(Dir + '_internal', True, True, True);
      RenameFile(Old('_internal'), Dir + '_internal');
    end;
    if FileExists(Old('{#Exe}')) then
    begin
      DeleteFile(Dir + '{#Exe}');
      RenameFile(Old('{#Exe}'), Dir + '{#Exe}');
    end;
  end;
  if IsUpdate then      { ArmLab closed for this: never leave the user without it }
    Exec(Dir + '{#Exe}', '--update-failed', Dir, SW_SHOWNORMAL, ewNoWait, Code);
end;

function InitializeUninstall: Boolean;
begin
  Result := True;
  while CheckForMutexes('ArmLabDesktopMutex') do
    if SuppressibleMsgBox('ArmLab is running. Close it, then press Retry.', mbInformation, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then
    begin
      Result := False;
      exit;
    end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Data: String;
begin
  if CurUninstallStep <> usPostUninstall then exit;
  Data := ExpandConstant('{localappdata}\ArmLabData');
  if not DirExists(Data) then exit;
  DelTree(Data + '\webview', True, True, True);
  DelTree(Data + '\logs', True, True, True);
  { silent: the answer is No }
  if SuppressibleMsgBox('Also delete your arm calibration backups and saved tricks?' + #13#10#13#10 + Data,
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
    DelTree(Data, True, True, True);
end;
