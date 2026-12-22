-- Fixing tags (docs/PLAN.md phase 7) puts a new file with corrected tags in a file's place.
--
-- A new session kind, 'retag', and a new action, 'retag': one operation covers both moves, the
-- untouched original into the quarantine and the new file into its place, because a crash
-- between them has to be settled as one thing. The triggers of 0005 are replaced by the same
-- triggers with the new values added. Nothing else changes.

DROP TRIGGER op_sessions_valid_insert;
DROP TRIGGER op_sessions_valid_update;
DROP TRIGGER operations_valid_insert;
DROP TRIGGER operations_valid_update;

CREATE TRIGGER op_sessions_valid_insert BEFORE INSERT ON op_sessions
WHEN NEW.kind NOT IN ('remove', 'undo', 'organize', 'import', 'retag')
  OR NEW.state NOT IN ('planned', 'running', 'done', 'partial', 'cancelled', 'failed',
                       'undone', 'partially_undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown session kind or state');
END;

CREATE TRIGGER op_sessions_valid_update BEFORE UPDATE ON op_sessions
WHEN NEW.kind NOT IN ('remove', 'undo', 'organize', 'import', 'retag')
  OR NEW.state NOT IN ('planned', 'running', 'done', 'partial', 'cancelled', 'failed',
                       'undone', 'partially_undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown session kind or state');
END;

CREATE TRIGGER operations_valid_insert BEFORE INSERT ON operations
WHEN NEW.action NOT IN ('remove', 'restore', 'move', 'copy', 'import', 'retag')
  OR NEW.state NOT IN ('pending', 'done', 'failed', 'skipped', 'needs_attention', 'undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown operation action or state');
END;

CREATE TRIGGER operations_valid_update BEFORE UPDATE ON operations
WHEN NEW.action NOT IN ('remove', 'restore', 'move', 'copy', 'import', 'retag')
  OR NEW.state NOT IN ('pending', 'done', 'failed', 'skipped', 'needs_attention', 'undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown operation action or state');
END;
