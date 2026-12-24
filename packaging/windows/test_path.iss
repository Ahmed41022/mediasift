; Tries path.iss with many texts. It installs nothing: test_install.ps1 compiles it, runs it with
; /RESULTS=FILE, and reads what is in the file.
[Setup]
AppName=MediaSift PATH test
AppVersion=1
AppId=MediaSift-path-test
CreateAppDir=no
Uninstallable=no
PrivilegesRequired=lowest
OutputBaseFilename=test-path

[Code]
#include "path.iss"

var
  Problems: String;

procedure Expect(const What, Found, Wanted: String);
begin
  if Found <> Wanted then
    Problems := Problems + What + ': [' + Found + '] and not [' + Wanted + ']'#13#10;
end;

procedure ExpectHas(const Path, Folder: String; const Wanted: Boolean);
begin
  if PathHas(Path, Folder) <> Wanted then
    Problems := Problems + 'PathHas is wrong for [' + Path + ']'#13#10;
end;

// Adding gives After, and taking it out again gives Before to the last character.
procedure ExpectRoundTrip(const Before, After: String);
begin
  Expect('added to [' + Before + ']', PathWith(Before, 'C:\M S'), After);
  Expect('taken out of [' + After + ']', PathWithout(After, 'C:\M S'), Before);
  ExpectHas(After, 'C:\M S', True);
end;

procedure TryAll;
var
  Long: String;
begin
  ExpectRoundTrip('', 'C:\M S');
  ExpectRoundTrip('C:\a', 'C:\a;C:\M S');
  ExpectRoundTrip('C:\a;', 'C:\a;C:\M S;');
  ExpectRoundTrip('C:\a;;', 'C:\a;;C:\M S;');
  ExpectRoundTrip(';', ';C:\M S;');
  ExpectRoundTrip(' C:\a ; "C:\b;c";%X%\d', ' C:\a ; "C:\b;c";%X%\d;C:\M S');
  Long := StringOfChar('x', 20000);
  ExpectRoundTrip(Long, Long + ';C:\M S');
  // Others have added something since.
  Expect('first', PathWithout('C:\M S;C:\b', 'C:\M S'), 'C:\b');
  Expect('middle', PathWithout('C:\a;C:\M S;C:\b;', 'C:\M S'), 'C:\a;C:\b;');
  // Not ours, or not there.
  Expect('longer', PathWithout('C:\M S 2;C:\M S\bin', 'C:\M S'), 'C:\M S 2;C:\M S\bin');
  Expect('end of another', PathWithout('D:\C:\M S', 'C:\M S'), 'D:\C:\M S');
  Expect('absent', PathWithout('C:\a;', 'C:\M S'), 'C:\a;');
  Expect('nothing', PathWithout('C:\a;;C:\b', ''), 'C:\a;;C:\b');
  Expect('empty', PathWithout('', 'C:\M S'), '');
  // Other ways to write the same folder.
  ExpectHas('C:\a;"c:\m s\" ;C:\b', 'C:\M S', True);
  ExpectHas('C:\a;C:\M S\bin;C:\M S 2;', 'C:\M S', False);
  ExpectHas('', 'C:\M S', False);
end;

function InitializeSetup: Boolean;
begin
  TryAll;
  if Problems = '' then
    Problems := 'ok';
  SaveStringToFile(ExpandConstant('{param:results}'), Utf8Encode(Problems), False);
  Result := False;
end;
