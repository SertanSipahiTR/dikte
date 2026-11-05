; What the Windows download is: the directory PyInstaller built, wrapped in the
; setup program Windows expects. Run it through build_windows.py --setup, which
; draws the icon, builds that directory, puts an ffmpeg in it and passes the
; version in; ISCC on its own has none of that.
;
; Per user rather than per machine. It keeps the whole thing out of the way of
; the administrator prompt, which for something a person is trying out is the
; difference between a download and a phone call to whoever owns the laptop,
; and nothing here writes outside the account anyway.

#ifndef Version
  #define Version "0.0.0"
#endif
#ifndef Source
  #define Source "dist\Dikte"
#endif
#ifndef Icon
  #define Icon "build\dikte.ico"
#endif

[Setup]
; The identifier Add/Remove Programs files this under, and what an update
; recognises the older installation by. It never changes.
AppId=io.github.sertansipahitr.dikte
AppName=Dikte
AppVersion={#Version}
AppPublisher=Sertan Sipahi
; A separate directory keeps this fork from overwriting an installed upstream
; build. Settings and recordings deliberately keep the established Dikte data
; namespace so an existing user does not lose their history during migration.
DefaultDirName={localappdata}\Programs\Dikte-sertansipahitr
DefaultGroupName=Dikte (sertansipahitr)
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=dist
OutputBaseFilename=Dikte-{#Version}-x64-setup
SetupIconFile={#Icon}
UninstallDisplayIcon={app}\Dikte.exe
WizardStyle=modern
; Most of the download is Qt and ffmpeg, both of which compress well, and the
; slower setting is a minute of a build machine's time against a smaller file
; for everybody who downloads it.
Compression=lzma2/max
SolidCompression=yes
; An update over a running Dikte would otherwise fail on the executable it
; cannot replace. PrepareToInstall below asks Dikte itself to quit first;
; Restart Manager is what is left for anything else holding a file.
CloseApplications=yes
RestartApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
; On by default: Dikte is a tray application holding a global shortcut, and one
; that is not running when you press the key is one that does nothing.
Name: "autostart"; Description: "Start Dikte when I sign in"

[Files]
Source: "{#Source}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[InstallDelete]
; The PyInstaller layout of an older version, replaced whole: a file it
; named that this one no longer does would otherwise sit beside the new
; ones for the life of the install, after every update - an old Qt DLL or
; a stale numpy that nothing runs and nothing removes. PrepareToInstall
; has seen to it that nothing of the old version is running by now.
Type: filesandordirs; Name: "{app}\_internal"

[Run]
Filename: "{app}\Dikte.exe"; Description: "Start Dikte"; \
    Flags: nowait postinstall skipifsilent
; A silent update has no checkbox to tick: the Dikte it closed comes back.
Filename: "{app}\Dikte.exe"; Flags: nowait; Check: ReopenAfterSilentUpdate

[Code]
{ WindowsApps is on the user's PATH. Always provide a fork-specific command;
  claim the short `dikte` name only when absent or already owned by this
  installation. Never remove a value or file another installation owns. }

const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  ForkRunName = 'Dikte-sertansipahitr';
  ShortcutDescription = 'Dikte (sertansipahitr): press the shortcut, talk, and it types';
  { A quit stops the jobs in flight and keeps what they had, which can take
    a while behind a meeting being written up; a minute is generous. }
  QuitWaitMs = 60000;

var
  ClosedForUpdate: Boolean;

{ The account name the way Python's getpass.getuser() reads it, which is
  what ipc.py names Dikte's mutex after. }
function AccountName(): String;
begin
  Result := GetEnv('LOGNAME');
  if Result = '' then Result := GetEnv('USER');
  if Result = '' then Result := GetEnv('LNAME');
  if Result = '' then Result := GetEnv('USERNAME');
  if Result = '' then Result := GetUserNameString();
end;

{ What ipc.claim_single_instance holds for as long as Dikte runs. }
function DikteMutex(): String;
begin
  Result := 'Local\dikte-' + AccountName();
end;

{ Restart Manager could not close a running Dikte, and a silent update went
  on to empty _internal under it and then gave up, leaving neither version
  able to start. So Dikte is asked through its own quit, which keeps a
  recording in progress, and waited for. One still running stops the setup
  here, before a file is touched. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Cli: String;
  Code, Waited: Integer;
begin
  Result := '';
  if not CheckForMutexes(DikteMutex()) then Exit;
  Log('Dikte is running; asking it to quit');
  Cli := ExpandConstant('{app}\dikte-cli.exe');
  if not FileExists(Cli) then
    Log('No command line to ask it with: ' + Cli)
  else if not Exec(Cli, 'quit', '', SW_HIDE, ewWaitUntilTerminated, Code) then
    Log('Could not run: ' + Cli);
  Waited := 0;
  while CheckForMutexes(DikteMutex()) and (Waited < QuitWaitMs) do begin
    Sleep(250);
    Waited := Waited + 250;
  end;
  if CheckForMutexes(DikteMutex()) then begin
    Log('Dikte was still running after the wait; nothing was changed');
    Result := 'Dikte is still running. Quit it from its tray icon, then run this setup again.';
  end else begin
    Log('Dikte quit after ' + IntToStr(Waited) + ' ms');
    ClosedForUpdate := True;
  end;
end;

function ReopenAfterSilentUpdate(): Boolean;
begin
  Result := ClosedForUpdate and WizardSilent();
end;

function ShortcutPath(): String;
begin
  Result := ExpandConstant('{autoprograms}\Dikte (sertansipahitr).lnk');
end;

function OwnsShortcut(RequireInstalledTarget: Boolean): Boolean;
var
  Shell, Link: Variant;
begin
  Result := False;
  if not FileExists(ShortcutPath()) then Exit;
  try
    Shell := CreateOleObject('WScript.Shell');
    Link := Shell.CreateShortcut(ShortcutPath());
    Result := (String(Link.Description) = ShortcutDescription) and
      ((not RequireInstalledTarget) or
       SameText(String(Link.TargetPath), ExpandConstant('{app}\Dikte.exe')));
  except
    Log('Could not inspect Start Menu shortcut: ' + ShortcutPath());
  end;
end;

procedure WriteOwnedShortcut();
begin
  if FileOrDirExists(ShortcutPath()) and not OwnsShortcut(False) then begin
    Log('Preserving foreign Start Menu shortcut: ' + ShortcutPath());
    Exit;
  end;
  try
    CreateShellLink(ShortcutPath(), ShortcutDescription,
      ExpandConstant('{app}\Dikte.exe'), '', ExpandConstant('{app}'),
      ExpandConstant('{app}\Dikte.exe'), 0, SW_SHOWNORMAL);
  except
    Log('Could not write Start Menu shortcut: ' + ShortcutPath());
  end;
end;

function ShimDir(): String;
begin
  Result := ExpandConstant('{localappdata}\Microsoft\WindowsApps');
end;

function ShimPath(Name: String): String;
begin
  Result := ShimDir() + '\' + Name + '.cmd';
end;

function RunCommand(): String;
begin
  Result := '"' + ExpandConstant('{app}\Dikte.exe') + '" --autostart';
end;

function OwnsRunCommand(Existing: String): Boolean;
begin
  { Accept this installation's previous command when upgrading. Other
    installations and source-checkout commands keep their own ownership. }
  Result := (Existing = RunCommand()) or
    (Existing = '"' + ExpandConstant('{app}\Dikte.exe') + '"');
end;

function ShimBody(): String;
begin
  Result := '@echo off' + #13#10
          + 'rem Dikte installer: io.github.sertansipahitr.dikte' + #13#10
          + '"' + ExpandConstant('{app}\dikte-cli.exe') + '" %*' + #13#10;
end;

function OwnsShim(Path: String): Boolean;
var
  Existing: AnsiString;
begin
  Result := LoadStringFromFile(Path, Existing) and
    ((String(Existing) = ShimBody()) or
     (String(Existing) = '@echo off' + #13#10 +
       '"' + ExpandConstant('{app}\dikte-cli.exe') + '" %*' + #13#10));
end;

procedure WriteOwnedShim(Name: String);
var
  Path: String;
begin
  Path := ShimPath(Name);
  if not FileExists(Path) or OwnsShim(Path) then begin
    if not SaveStringToFile(Path, ShimBody(), False) then
      Log('Could not write command launcher: ' + Path);
  end else
    Log('Preserving foreign command launcher: ' + Path);
end;

procedure RemoveOwnedRun(Name: String);
var
  Existing: String;
begin
  if RegQueryStringValue(HKCU, RunKey, Name, Existing) and
     OwnsRunCommand(Existing) then
    RegDeleteValue(HKCU, RunKey, Name);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Existing: String;
begin
  if CurStep <> ssPostInstall then Exit;
  WriteOwnedShortcut();
  if DirExists(ShimDir()) then begin
    WriteOwnedShim('dikte-sertansipahitr');
    WriteOwnedShim('dikte');
  end;
  if WizardIsTaskSelected('autostart') then begin
    if RegValueExists(HKCU, RunKey, ForkRunName) then begin
      if RegQueryStringValue(HKCU, RunKey, ForkRunName, Existing) and
         OwnsRunCommand(Existing) then begin
        if not RegWriteStringValue(HKCU, RunKey, ForkRunName, RunCommand()) then
          Log('Could not refresh fork autostart value');
      end else
        Log('Preserving foreign autostart value: ' + ForkRunName);
    end else if not RegWriteStringValue(HKCU, RunKey, ForkRunName, RunCommand()) then
      Log('Could not write fork autostart value');
  end else
    RemoveOwnedRun(ForkRunName);
  { Migrate only the fork's old shared value; preserve upstream's Dikte. }
  if RegQueryStringValue(HKCU, RunKey, 'Dikte', Existing) and
     OwnsRunCommand(Existing) then
    RegDeleteValue(HKCU, RunKey, 'Dikte');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep <> usUninstall then Exit;
  if OwnsShortcut(True) then
    DeleteFile(ShortcutPath());
  RemoveOwnedRun(ForkRunName);
  RemoveOwnedRun('Dikte');
  if OwnsShim(ShimPath('dikte-sertansipahitr')) then
    DeleteFile(ShimPath('dikte-sertansipahitr'));
  if OwnsShim(ShimPath('dikte')) then
    DeleteFile(ShimPath('dikte'));
end;
