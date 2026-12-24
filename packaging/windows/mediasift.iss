; The Windows installer. Compiled by build.ps1, which gives:
;   AppVersion   the version, such as 1.2.3
;   AppNumbers   the same as four numbers, as Windows wants it in the properties of a file
;   Bundle       the folder that packaging/build.py made
;   Icons        the folder that packaging/icons.py made
;   Marker       the file installed-by-setup.txt, which names everything in Bundle
;   SignWith     optional: the name of a sign tool given to the compiler with /S
;
; What it must never do: touch a file it did not put there. Not the library, not a quarantine
; folder, not what else lies in the folder that somebody chose. So there are no sections
; [InstallDelete] and [UninstallDelete], and only MoveOldPartsAway and its helpers clear a folder.
#if Ver < EncodeVer(6, 7, 0)
  #error Inno Setup 6.7 or newer is needed
#endif
#ifndef Marker
  #error Compile this with build.ps1
#endif
#define Site "https://github.com/Ahmed41022/mediasift"
#ifdef SignWith
  #define Signed "signonce"
#else
  #define Signed ""
#endif

[Setup]
; Never change it: an update finds the older version by it.
AppId={{D68E5F93-0EE3-4C3E-A18F-96D0907B73A4}
AppName=MediaSift
AppVersion={#AppVersion}
AppVerName=MediaSift {#AppVersion}
AppPublisher=Ahmed Ragab
AppPublisherURL={#Site}
AppSupportURL={#Site}/issues
AppUpdatesURL={#Site}/releases
AppCopyright=Copyright (c) 2026 Ahmed Ragab
VersionInfoVersion={#AppNumbers}
VersionInfoTextVersion={#AppVersion}
VersionInfoProductTextVersion={#AppVersion}
VersionInfoDescription=MediaSift Setup

; Windows 10 version 1809 is the oldest one that Qt runs on.
MinVersion=10.0.17763
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; For one user, without administrator rights, unless all users are chosen.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\MediaSift
DisableProgramGroupPage=yes
ChangesEnvironment=yes
; Setup never closes MediaSift by itself, as that may be moving files: see AskToClose.
CloseApplications=no

LicenseFile={#Bundle}\LICENSE.txt
WizardStyle=modern dynamic
SetupIconFile={#Icons}\mediasift.ico
WizardSmallImageFile={#Icons}\mediasift-64.png,{#Icons}\mediasift-128.png,{#Icons}\mediasift-256.png
UninstallDisplayName=MediaSift
UninstallDisplayIcon={app}\mediasift-window.exe
OutputBaseFilename=MediaSift-{#AppVersion}-windows-x64-setup
Compression=lzma2/max
SolidCompression=yes
#ifdef SignWith
SignTool={#SignWith}
#endif

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "ar"; MessagesFile: "compiler:Languages\Arabic.isl"

[Messages]
en.WinVersionTooLowError=MediaSift needs Windows 10 version 1809 or newer.
ar.WinVersionTooLowError=يحتاج MediaSift إلى Windows 10 الإصدار 1809 أو أحدث.
en.OnlyOnTheseArchitectures=MediaSift needs a 64-bit Windows.
ar.OnlyOnTheseArchitectures=يحتاج MediaSift إلى نسخة 64 بت من Windows.
en.FinishedLabel=MediaSift is installed. You find it in the Start menu.%n%nVideos and music also need ffmpeg, a separate free program. If you do not have it, open a terminal and type:%n%nwinget install Gyan.FFmpeg
ar.FinishedLabel=تم تثبيت MediaSift. ستجده في قائمة ابدأ.%n%nتحتاج الفيديوهات والموسيقى أيضاً إلى ffmpeg، وهو برنامج مجاني منفصل. إذا لم يكن لديك، فافتح نافذة الأوامر واكتب:%n%nwinget install Gyan.FFmpeg
en.ConfirmUninstall=Remove %1 from this computer?%n%nOnly the program is removed. These stay, and you can delete them yourself:%n%n- The library with your decisions, settings and history. Unless you chose another folder, it is in %%LOCALAPPDATA%%\mediasift%n%n- The files you removed with MediaSift. They are in the folders named .mediasift-quarantine inside your own folders.
ar.ConfirmUninstall=هل تريد إزالة %1 من هذا الجهاز؟%n%nيُزال البرنامج فقط. ويبقى ما يلي، ويمكنك حذفه بنفسك:%n%n- المكتبة، وفيها قراراتك والإعدادات والسجل. إن لم تختر مجلداً آخر فهي في:%n%%LOCALAPPDATA%%\mediasift%n%n- الملفات التي أزلتها باستخدام MediaSift. وهي داخل مجلداتك في مجلدات العزل المسماة:%n.mediasift-quarantine
en.UninstalledAll=%1 was removed. Your library in %%LOCALAPPDATA%%\mediasift and the folders named .mediasift-quarantine are still there.
ar.UninstalledAll=أُزيل %1. وما زالت هذه المجلدات موجودة:%n%n%%LOCALAPPDATA%%\mediasift%n.mediasift-quarantine

[CustomMessages]
en.PathTask=Add the command "mediasift" to the PATH, for use in a terminal
ar.PathTask=إضافة الأمر mediasift إلى PATH لاستخدامه في نافذة الأوامر
en.PathGroup=Command line:
ar.PathGroup=سطر الأوامر:
en.Running=MediaSift is running. Close its windows and the commands that still run, then choose Retry.
ar.Running=برنامج MediaSift يعمل الآن. أغلق نوافذه وأوامره التي لم تنتهِ، ثم اختر إعادة المحاولة.
en.StillRunning=MediaSift is running, so nothing was changed. Close it, then start this again.
ar.StillRunning=برنامج MediaSift يعمل الآن، لذلك لم يتغير شيء. أغلقه ثم ابدأ من جديد.
en.FolderTaken=This folder already has something named "%1" that Setup did not put there. Nothing was changed.%n%nChoose another folder, for example a new one inside this one.
ar.FolderTaken=يوجد في هذا المجلد شيء باسم "%1" لم يضعه برنامج التثبيت. لم يتغير شيء.%n%nاختر مجلداً آخر، مثلاً مجلداً جديداً داخل هذا المجلد.
en.InstalledElsewhere=MediaSift is already installed in another folder:%n%n%1%n%nTo move it, uninstall it there first. Your library stays.
ar.InstalledElsewhere=برنامج MediaSift مثبت بالفعل في مجلد آخر:%n%n%1%n%nلنقله، أزِل تثبيته من هناك أولاً. ستبقى مكتبتك.
en.InUse=Another program uses a file of MediaSift in this folder:%n%n%1%n%nClose it, then choose Retry.
ar.InUse=يستخدم برنامج آخر أحد ملفات MediaSift في هذا المجلد:%n%n%1%n%nأغلقه ثم اختر إعادة المحاولة.
en.PathNotAdded=MediaSift is installed, but its folder could not be added to the PATH, which was left as it was. The program works without it.
ar.PathNotAdded=تم تثبيت MediaSift، لكن تعذرت إضافة مجلده إلى PATH، وبقي PATH كما كان. يعمل البرنامج من دون ذلك.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "path"; Description: "{cm:PathTask}"; GroupDescription: "{cm:PathGroup}"; Flags: unchecked

[Files]
; The marker first, so that an installation that was cut off is known as ours. The programs last:
; until they are replaced, stopping an update brings the older version back.
Source: "{#Marker}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Bundle}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#Bundle}\*"; Excludes: "\_internal\*,\*.exe"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#Bundle}\*.exe"; DestDir: "{app}"; Flags: ignoreversion {#Signed}

[Icons]
Name: "{autoprograms}\MediaSift"; Filename: "{app}\mediasift-window.exe"
Name: "{autodesktop}\MediaSift"; Filename: "{app}\mediasift-window.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\mediasift-window.exe"; Description: "{cm:LaunchProgram,MediaSift}"; Flags: nowait postinstall skipifsilent

[Code]
#include "path.iss"

const
  MarkerName = 'installed-by-setup.txt';
  MarkerId = 'D68E5F93-0EE3-4C3E-A18F-96D0907B73A4';
  Parts = '_internal';
  OldParts = '_internal.mediasift-old';
  LongestPath = 32000;    // Windows allows 32,767 characters for all variables of a process.
  OpenToWrite = $42;      // fmOpenReadWrite or fmShareDenyNone

var
  PathEntry: String;      // Our entry in the PATH after this setup; empty for none.
  PathEntryBefore: String;
  PathRefused: Boolean;
  PartsMoved, Installed: Boolean;

// ------------------------------------------------------------------ what is ours in a folder

// Whether the marker file has this line. A file that is not there has none.
function HasLine(const FileName, Line: String): Boolean;
var
  Lines: TArrayOfString;
  I: Integer;
begin
  Result := False;
  if LoadStringsFromFile(FileName, Lines) then
    for I := 0 to GetArrayLength(Lines) - 1 do
      if CompareText(Lines[I], Line) = 0 then
        Result := True;
end;

// Whether an earlier setup put this name into the folder.
function IsOurs(const Folder, Name: String): Boolean;
var
  Marker: String;
begin
  Marker := AddBackslash(Folder) + MarkerName;
  Result := HasLine(Marker, MarkerId) and HasLine(Marker, Name);
end;

// Why nothing can be installed into this folder; empty when it can. Installing would replace what
// has a name of ours, and uninstalling would remove it.
function FolderProblem(const Folder: String): String;
var
  Names: TArrayOfString;
  Before: String;
  I: Integer;
begin
  Result := '';
  Before := WizardForm.PrevAppDir;
  if (Before <> '') and not PathSame(Before, Folder) and IsOurs(Before, MarkerName) then
  begin
    Result := FmtMessage(CustomMessage('InstalledElsewhere'), [Before]);
    Exit;
  end;
  ExtractTemporaryFile(MarkerName);
  if not LoadStringsFromFile(ExpandConstant('{tmp}\') + MarkerName, Names) then
    RaiseException('The list of files cannot be read');
  for I := 0 to GetArrayLength(Names) - 1 do
    if (Result = '') and (Names[I] <> '') and (Names[I][1] <> '#') then
      if FileOrDirExists(AddBackslash(Folder) + Names[I]) and not IsOurs(Folder, Names[I]) then
        Result := FmtMessage(CustomMessage('FolderTaken'), [Names[I]]);
end;

// ------------------------------------------------------------------ a MediaSift that runs

// Windows lets nobody write to a program that runs. A virus scanner may hold it for a moment.
function IsHeld(const FileName: String): Boolean;
var
  Stream: TFileStream;
  Tries: Integer;
begin
  Result := FileExists(FileName);
  Tries := 5;
  while Result and (Tries > 0) do
  begin
    Tries := Tries - 1;
    try
      Stream := TFileStream.Create(FileName, OpenToWrite);
      Stream.Free;
      Result := False;
    except
      Sleep(200);
    end;
  end;
end;

function IsRunning(const Folder: String): Boolean;
begin
  Result := IsHeld(AddBackslash(Folder) + 'mediasift.exe')
    or IsHeld(AddBackslash(Folder) + 'mediasift-window.exe');
end;

// Asks until MediaSift is closed. False when the user gives up, or when nobody can be asked.
function AskToClose(const Folder: String): Boolean;
begin
  Result := not IsRunning(Folder);
  while not Result do
  begin
    if SuppressibleMsgBox(CustomMessage('Running'), mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then
      Exit;
    Result := not IsRunning(Folder);
  end;
end;

// ------------------------------------------------------------------ the parts of the old version

// Moves the old _internal away in one step, or changes nothing and stops the setup. It is only
// removed when the new version is there, so that stopping an update can bring it back.
procedure MoveOldPartsAway(const Folder: String);
var
  Current, Old: String;
begin
  Current := AddBackslash(Folder) + Parts;
  Old := AddBackslash(Folder) + OldParts;
  if not IsOurs(Folder, Parts) then
    Exit;
  if DirExists(Old) then
    DelTree(Old, True, True, True);
  if not DirExists(Current) then
    Exit;
  while not RenameFile(Current, Old) do
    if SuppressibleMsgBox(FmtMessage(CustomMessage('InUse'), [Current]), mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then
      Abort;
  PartsMoved := True;
end;

procedure RemoveOldParts(const Folder: String);
begin
  if DirExists(AddBackslash(Folder) + OldParts) then
    if not DelTree(AddBackslash(Folder) + OldParts, True, True, True) then
      Log('Some files of the older version could not be removed.');
end;

procedure BringOldPartsBack(const Folder: String);
begin
  if DirExists(AddBackslash(Folder) + Parts) then
    Log('A new ' + Parts + ' is there: the older one is not brought back.')
  else if RenameFile(AddBackslash(Folder) + OldParts, AddBackslash(Folder) + Parts) then
    Log('The older version was brought back.');
end;

// ------------------------------------------------------------------ the PATH

function EnvironmentKey: String;
begin
  if IsAdminInstallMode then
    Result := 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'
  else
    Result := 'Environment';
end;

// False when there is a PATH that cannot be read: then it must not be written either.
function ReadPath(var Path: String): Boolean;
begin
  Path := '';
  Result := RegQueryStringValue(HKEY_AUTO, EnvironmentKey, 'Path', Path)
    or not RegValueExists(HKEY_AUTO, EnvironmentKey, 'Path');
end;

// Keeps the kind of the value. One that would be empty was not there before.
function WritePath(const Path: String): Boolean;
begin
  if Path = '' then
    Result := RegDeleteValue(HKEY_AUTO, EnvironmentKey, 'Path')
  else if RegValueExists(HKEY_AUTO, EnvironmentKey, 'Path') then
    Result := RegWriteStringValue(HKEY_AUTO, EnvironmentKey, 'Path', Path)
  else
    Result := RegWriteExpandStringValue(HKEY_AUTO, EnvironmentKey, 'Path', Path);
end;

procedure RemoveFromPath(const Folder: String);
var
  Path: String;
begin
  if (Folder <> '') and ReadPath(Path) and (PathWithout(Path, Folder) <> Path) then
    if not WritePath(PathWithout(Path, Folder)) then
      Log('The entry could not be taken out of the PATH.');
end;

// Decides about the PATH before anything is written, as the choice is stored with the uninstall
// data. An entry that somebody else made is left alone, and will not be removed either.
procedure PlanPath(const Folder: String);
var
  Path: String;
  Readable: Boolean;
begin
  PathEntryBefore := GetPreviousData('PathEntry', '');
  PathEntry := '';
  if not WizardIsTaskSelected('path') then
    Exit;
  Readable := ReadPath(Path);
  if Readable and PathHas(Path, Folder) then
  begin
    if PathEntryBefore = Folder then
      PathEntry := Folder;
    Exit;
  end;
  // A ";" would cut the entry in two, and Windows would replace what stands between two "%".
  PathRefused := not Readable or (Length(Path) + Length(Folder) > LongestPath)
    or (Pos(';', Folder) > 0) or (Pos('%', Folder) > 0);
  if not PathRefused then
    PathEntry := Folder;
end;

procedure ChangePath;
var
  Path: String;
begin
  if PathEntryBefore <> PathEntry then
    RemoveFromPath(PathEntryBefore);
  if (PathEntry <> '') and ReadPath(Path) and not PathHas(Path, PathEntry) then
    PathRefused := not WritePath(PathWith(Path, PathEntry));
  if PathRefused then
    SuppressibleMsgBox(CustomMessage('PathNotAdded'), mbInformation, MB_OK, IDOK);
end;

procedure RegisterPreviousData(PreviousDataKey: Integer);
begin
  SetPreviousData(PreviousDataKey, 'PathEntry', PathEntry);
end;

// ------------------------------------------------------------------ what Setup calls

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Problem: String;
begin
  Result := True;
  if (CurPageID <> wpSelectDir) or WizardSilent then
    Exit;  // PrepareToInstall looks as well, and can say it without a message box.
  Problem := FolderProblem(WizardDirValue);
  Result := Problem = '';
  if not Result then
    MsgBox(Problem, mbError, MB_OK);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := FolderProblem(ExpandConstant('{app}'));
  if (Result = '') and not AskToClose(ExpandConstant('{app}')) then
    Result := CustomMessage('StillRunning');
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
  begin
    PlanPath(ExpandConstant('{app}'));
    MoveOldPartsAway(ExpandConstant('{app}'));
  end
  else if CurStep = ssPostInstall then
  begin
    Installed := True;
    RemoveOldParts(ExpandConstant('{app}'));
    ChangePath;
  end;
end;

procedure DeinitializeSetup;
begin
  if PartsMoved and not Installed then
    BringOldPartsBack(ExpandConstant('{app}'));
end;

function InitializeUninstall: Boolean;
begin
  Result := AskToClose(ExpandConstant('{app}'));
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    RemoveFromPath(GetPreviousData('PathEntry', ''));
    if IsOurs(ExpandConstant('{app}'), Parts) then
      RemoveOldParts(ExpandConstant('{app}'));
  end;
end;
