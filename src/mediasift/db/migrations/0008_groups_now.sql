-- Groups show what is there now, not what was there at the last search.
--
-- A file that was removed, or that a scan does not find, stays a member of its groups with its
-- decisions: an undo, or a scan that finds it again, brings all of it back. Until then nothing
-- shows it. So each group carries, beside the numbers of the search that found it, the numbers
-- of the members that are here now:
--
--   here_count  members whose file is here: present, in a folder that is switched on, and still
--               the content that was compared
--   here_bytes  the space these could free
--   shown       whether they still make a group of this kind
--
-- They are stored because groups are listed by the space they free, through an index. Triggers
-- put every group whose members may have come or gone in stale_groups, whoever changes a file
-- and why; Database.transaction counts these groups again right before it commits
-- (db/groups_now.py). So the numbers and the files change together or not at all.

ALTER TABLE match_groups ADD COLUMN here_count INTEGER NOT NULL DEFAULT 0 CHECK (here_count >= 0);
ALTER TABLE match_groups ADD COLUMN here_bytes INTEGER NOT NULL DEFAULT 0 CHECK (here_bytes >= 0);
ALTER TABLE match_groups ADD COLUMN shown INTEGER NOT NULL DEFAULT 0 CHECK (shown IN (0, 1));

-- What was compared is known by the size and the modified time the file had when the group was
-- stored, compared exactly, as the scanner tells a changed file. A file that is not that any
-- more is as good as gone, until the next search or until it is back as it was: nobody has ever
-- compared what is there now. MediaSift itself writes tags without changing the time, and often
-- not the size, so files.edition tells these contents apart: the operation that made the
-- present one, 0 for a file whose tags were never fixed.
ALTER TABLE files ADD COLUMN edition INTEGER NOT NULL DEFAULT 0;
ALTER TABLE match_members ADD COLUMN size INTEGER NOT NULL DEFAULT 0;
ALTER TABLE match_members ADD COLUMN mtime_ns INTEGER NOT NULL DEFAULT 0;
ALTER TABLE match_members ADD COLUMN edition INTEGER NOT NULL DEFAULT 0;

CREATE TABLE stale_groups (group_id INTEGER PRIMARY KEY) STRICT;

-- Not INSERT OR IGNORE: the statement that fires a trigger decides about its conflicts, and an
-- upsert of files would fail.
CREATE TRIGGER files_changed_stale_groups
AFTER UPDATE OF status, size, mtime_ns, edition, root_id ON files
WHEN NEW.status <> OLD.status OR NEW.size <> OLD.size OR NEW.mtime_ns <> OLD.mtime_ns
  OR NEW.edition <> OLD.edition OR NEW.root_id <> OLD.root_id
BEGIN
  INSERT INTO stale_groups SELECT group_id FROM match_members
    WHERE file_id = NEW.id AND group_id NOT IN (SELECT group_id FROM stale_groups);
END;

CREATE TRIGGER files_deleted_stale_groups BEFORE DELETE ON files
BEGIN
  INSERT INTO stale_groups SELECT group_id FROM match_members
    WHERE file_id = OLD.id AND group_id NOT IN (SELECT group_id FROM stale_groups);
END;

CREATE TRIGGER roots_changed_stale_groups AFTER UPDATE OF enabled ON roots
WHEN NEW.enabled <> OLD.enabled
BEGIN
  INSERT INTO stale_groups
    SELECT DISTINCT m.group_id FROM files f CROSS JOIN match_members m ON m.file_id = f.id
    WHERE f.root_id = NEW.id AND m.group_id NOT IN (SELECT group_id FROM stale_groups);
END;

CREATE VIEW members_here AS
SELECT m.group_id, m.file_id, m.distance, m.evidence, f.size
FROM match_members m
CROSS JOIN files f ON f.id = m.file_id AND f.status = 'present'
  AND f.size = m.size AND f.mtime_ns = m.mtime_ns AND f.edition = m.edition
CROSS JOIN roots r ON r.id = f.root_id AND r.enabled = 1;

-- The numbers of the groups in stale_groups. With every member here they are those of the
-- search. With some gone, a group stays only as far as the search has compared what is left:
--
--   exact           two different files of one content; names of one file are no copies
--   similar_image,  the members were compared with the centre and not all with each other, so
--   similar_video   without it nothing is known of them
--   similar_audio,  the same, and more than copies with identical bytes, which are exact
--   voice_note      duplicates (unless the search was told to take them)
--   video_clip      the long video, which is the centre, and a clip of it
--   burst           each shot was compared with the one before: no pause may be longer than
--                   the search allowed
--   audio_tags      files with the same tags that no group by content holds together
CREATE VIEW stale_groups_now AS
SELECT id, here, shown, CASE WHEN shown THEN bytes ELSE 0 END AS bytes
FROM (
  SELECT t.id, t.here,
    CASE
      WHEN t.here = t.member_count THEN 1
      WHEN t.here < 2 THEN 0
      WHEN t.kind = 'exact' THEN t.contents > 1
      WHEN t.kind IN ('similar_image', 'similar_video', 'video_clip') THEN t.centre
      WHEN t.kind IN ('similar_audio', 'voice_note') THEN
        t.centre AND (t.contents > 1 OR coalesce(json_extract(t.params, '$.include_exact'), 0))
      WHEN t.kind = 'burst' THEN (
        SELECT max(p.pause) <= coalesce(json_extract(t.params, '$.burst_seconds'), 0) + 0.000001
        FROM (
          SELECT h.distance - lag(h.distance) OVER (ORDER BY h.distance, h.file_id) AS pause
          FROM members_here h WHERE h.group_id = t.id
        ) p)
      WHEN t.kind = 'audio_tags' THEN NOT EXISTS (
        SELECT 1 FROM match_members a
        JOIN match_groups g ON g.id = a.group_id
          AND g.kind IN ('exact', 'similar_audio', 'voice_note')
        WHERE a.file_id = (SELECT min(h.file_id) FROM members_here h WHERE h.group_id = t.id)
          AND NOT EXISTS (
            SELECT 1 FROM members_here h
            WHERE h.group_id = t.id AND NOT EXISTS (
              SELECT 1 FROM match_members o
              WHERE o.group_id = a.group_id AND o.file_id = h.file_id)))
      ELSE 0
    END AS shown,
    CASE
      WHEN t.here = t.member_count THEN t.reclaimable_bytes
      WHEN t.kind = 'exact' THEN t.smallest * (t.contents - 1)
      WHEN t.kind = 'video_clip' THEN t.total - t.centre_size
      WHEN t.kind = 'audio_tags' THEN 0
      ELSE t.total - t.largest
    END AS bytes
  FROM (
    SELECT g.id, g.kind, g.member_count, g.reclaimable_bytes, r.params,
      count(f.id) AS here,
      sum(f.size) AS total,
      min(f.size) AS smallest,
      max(f.size) AS largest,
      max(f.id IS NOT NULL AND coalesce(json_type(m.evidence, '$.centre') = 'true', 0)) AS centre,
      sum(CASE WHEN json_type(m.evidence, '$.centre') = 'true' THEN f.size ELSE 0 END)
        AS centre_size,
      count(DISTINCT CASE
        WHEN f.id IS NULL THEN NULL
        WHEN g.kind = 'exact' THEN coalesce(json_extract(m.evidence, '$.hardlink_of'), f.id)
        WHEN g.kind IN ('similar_audio', 'voice_note') THEN coalesce(
          (SELECT x.value FROM features x
           WHERE x.file_id = f.id AND x.feature = 'full' AND x.status = 'ok'
             AND x.src_size = f.size AND x.src_mtime_ns = f.mtime_ns), f.id)
      END) AS contents
    FROM stale_groups s
    CROSS JOIN match_groups g ON g.id = s.group_id
    CROSS JOIN match_runs r ON r.id = g.run_id
    LEFT JOIN match_members m ON m.group_id = g.id
    LEFT JOIN files f ON f.id = m.file_id AND f.status = 'present'
      AND f.size = m.size AND f.mtime_ns = m.mtime_ns AND f.edition = m.edition
      AND f.root_id IN (SELECT id FROM roots WHERE enabled = 1)
    GROUP BY g.id
  ) t
);

DROP INDEX match_groups_kind_size;
DROP INDEX match_groups_size;

-- A library that is upgraded did not note what was compared: its members get what the files are
-- now. Its groups get the numbers that are right for the files missing in it.
UPDATE match_members SET size = f.size, mtime_ns = f.mtime_ns
FROM files f WHERE f.id = match_members.file_id;

UPDATE match_groups SET here_count = member_count, here_bytes = reclaimable_bytes, shown = 1;

INSERT INTO stale_groups
  SELECT g.id FROM match_groups g
  WHERE (SELECT count(*) FROM members_here h WHERE h.group_id = g.id) <> g.member_count;

UPDATE match_groups SET here_count = n.here, here_bytes = n.bytes, shown = n.shown
FROM stale_groups_now n WHERE n.id = match_groups.id;

DELETE FROM stale_groups;

CREATE INDEX match_groups_kind_size ON match_groups (kind, shown, here_bytes DESC, id);
CREATE INDEX match_groups_size ON match_groups (shown, here_bytes DESC, id);
