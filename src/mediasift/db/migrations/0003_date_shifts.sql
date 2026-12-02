-- Date shifts (docs/PLAN.md phase 5): corrections for a camera whose clock was wrong.
--
-- A shift never changes a file: it changes the date the organizer uses for the files it
-- covers, so removing the row undoes it. It covers the files of one camera (make and model),
-- of one root, or of one folder below a root, and only their EXIF or container dates.
-- taken_from (included) and taken_until (excluded) limit it to files taken in that window;
-- they are naive local times in ISO form, like metadata.taken_at, compared before shifting.
-- folder holds the exact bytes of the path below the root; folder_key is its path key under
-- the root's case rule, which is what files are compared by.

CREATE TABLE date_shifts (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  scope        TEXT    NOT NULL CHECK (scope IN ('camera', 'root', 'folder')),
  camera_make  TEXT,
  camera_model TEXT,
  root_id      INTEGER REFERENCES roots (id) ON DELETE CASCADE,
  folder       BLOB,
  folder_key   BLOB,
  seconds      INTEGER NOT NULL CHECK (seconds <> 0 AND abs(seconds) <= 3155760000),
  taken_from   TEXT,
  taken_until  TEXT,
  note         TEXT    NOT NULL DEFAULT '',
  created_at   TEXT    NOT NULL,
  CHECK ((scope = 'camera') = (camera_make IS NOT NULL AND camera_model IS NOT NULL)),
  CHECK ((scope = 'camera') = (root_id IS NULL)),
  CHECK ((scope = 'folder') = (folder IS NOT NULL AND folder_key IS NOT NULL)),
  CHECK (folder IS NULL OR length(folder) > 0),
  CHECK (taken_from IS NULL OR taken_until IS NULL OR taken_from < taken_until)
) STRICT;

CREATE INDEX date_shifts_root ON date_shifts (root_id) WHERE root_id IS NOT NULL;
