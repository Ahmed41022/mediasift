// One entry in the text of a PATH: found, added, taken out again. Nothing here reads or writes
// the registry, so test_path.iss can try it with any text.

// The folder an entry means: people write quotes, spaces and a backslash at the end.
function PlainFolder(const Entry: String): String;
begin
  Result := AnsiLowercase(RemoveBackslashUnlessRoot(Trim(RemoveQuotes(Trim(Entry)))));
end;

function PathHas(const Path, Folder: String): Boolean;
var
  Rest: String;
  Stop: Integer;
begin
  Result := False;
  Rest := Path + ';';
  while (Rest <> '') and not Result do
  begin
    Stop := Pos(';', Rest);
    Result := (Stop > 1) and (PlainFolder(Copy(Rest, 1, Stop - 1)) = PlainFolder(Folder));
    Delete(Rest, 1, Stop);
  end;
end;

// Adds at the end, so that no other program is hidden by ours. A PATH that ends with ";" gets one
// at the end again: PathWithout can tell by it how the PATH looked before.
function PathWith(const Path, Folder: String): String;
begin
  if Path = '' then
    Result := Folder
  else if Path[Length(Path)] = ';' then
    Result := Path + Folder + ';'
  else
    Result := Path + ';' + Folder;
end;

// Takes out the one entry that is written exactly like Folder, with the ";" that came with it.
// Every other character stays, whatever has been added around it since.
function PathWithout(const Path, Folder: String): String;
var
  Start, Next: Integer;
begin
  Result := Path;
  Start := Pos(';' + Folder + ';', ';' + Path + ';');
  if (Folder = '') or (Start = 0) then
    Exit;
  Next := Start + Length(Folder);
  if (Start = 1) or (Next = Length(Path)) then
    Delete(Result, Start, Length(Folder) + 1)
  else
    Delete(Result, Start - 1, Length(Folder) + 1);
end;
