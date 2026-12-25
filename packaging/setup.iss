; The Setup program. Built by packaging/build.py. For this user only, so no administrator password.
#define Name "Bambu Studio MCP"

[Setup]
AppId={{6B0B7C1E-2C0B-4B0E-9C55-6E3F6B1B7A21}
AppName={#Name}
AppVersion={#Version}
AppPublisher=Not made by Bambu Lab
VersionInfoVersion={#Version}
VersionInfoDescription={#Name} Setup
DefaultDirName={localappdata}\Programs\{#Name}
DefaultGroupName={#Name}
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputBaseFilename=BambuStudioMCP-Setup
Compression=lzma2/max
SolidCompression=yes
LZMANumBlockThreads=4
SetupIconFile={#App}\icon.ico
UninstallDisplayIcon={app}\icon.ico
WizardStyle=modern
CloseApplications=no
InfoBeforeFile=before.txt

[Tasks]
Name: website; Description: "Include the phone website (see the printer, queue prints and chat from your phone at home)"; Flags: unchecked

[InstallDelete]
; an older version's files must not stay beside the new ones
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\website"
Type: filesandordirs; Name: "{app}\node"
Type: filesandordirs; Name: "{app}\licenses"

[Files]
Source: "{#App}\python\*"; DestDir: "{app}\python"; Flags: recursesubdirs ignoreversion
Source: "{#App}\licenses\*"; DestDir: "{app}\licenses"; Flags: recursesubdirs ignoreversion
Source: "{#App}\docs\*"; DestDir: "{app}\docs"; Flags: recursesubdirs ignoreversion
Source: "{#App}\guide.html"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#App}\icon.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#App}\installed.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#App}\website\*"; DestDir: "{app}\website"; Flags: recursesubdirs ignoreversion; Tasks: website
Source: "{#App}\node\*"; DestDir: "{app}\node"; Flags: ignoreversion; Tasks: website

[Icons]
Name: "{group}\Setup and calibration"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I -m bambu_mcp.setup"; WorkingDir: "{app}"; IconFilename: "{app}\icon.ico"
Name: "{group}\Printer check"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I -m bambu_mcp.setup --page check"; WorkingDir: "{app}"; IconFilename: "{app}\icon.ico"
Name: "{group}\Guide"; Filename: "{app}\guide.html"
Name: "{group}\Uninstall"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-I -m bambu_mcp.setup"; WorkingDir: "{app}"; Description: "Open Setup and calibration"; Flags: postinstall nowait skipifsilent

[UninstallRun]
; takes the entries out of AI apps, the Startup shortcuts, and stops the website
Filename: "{app}\python\python.exe"; Parameters: "-I -m bambu_mcp.setup --uninstall"; WorkingDir: "{app}"; Flags: runhidden waituntilterminated; RunOnceId: "TakeBack"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\website"

[Code]
// Stop only programs that run from this program's own folder (AI apps start them and may still hold them).
procedure StopOwn;
var
  Code: Integer;
  Dir: String;
begin
  Dir := ExpandConstant('{app}');
  if not DirExists(Dir + '\python') then exit;
  StringChangeEx(Dir, '''', '''''', True);
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -ExecutionPolicy Bypass -Command "$d=''' + Dir + '\''; Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith($d, ''OrdinalIgnoreCase'') } | Stop-Process -Force; Start-Sleep -Milliseconds 700"',
    '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopOwn;
  Result := '';
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Home: String;
begin
  // before "TakeBack" runs and the files go
  if Step = usUninstall then StopOwn;
  if Step = usPostUninstall then begin
    Home := GetEnv('USERPROFILE') + '\{#Name}';
    if DirExists(Home + '\data') and not UninstallSilent then
      if MsgBox('Also delete your settings, sliced files and photos?' + #13#10 + #13#10 + Home + #13#10 + #13#10 + 'This can''t be undone. Choose No to keep them for later.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(Home, True, True, True);
  end;
end;
