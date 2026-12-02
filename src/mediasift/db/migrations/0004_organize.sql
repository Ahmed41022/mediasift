-- Organizing (docs/PLAN.md phase 5) moves files into a target folder, logged like removals.
--
-- A new session kind, 'organize', and two new actions: 'move' renames a file on its own
-- volume, 'copy' makes a verified copy on another volume (the original then goes to the
-- quarantine as a 'remove'). The triggers of 0002 list the values they accept, so they are
-- replaced by the same triggers with the new values added. Nothing else changes.

DROP TRIGGER op_sessions_valid_insert;
DROP TRIGGER op_sessions_valid_update;
DROP TRIGGER operations_valid_insert;
DROP TRIGGER operations_valid_update;

CREATE TRIGGER op_sessions_valid_insert BEFORE INSERT ON op_sessions
WHEN NEW.kind NOT IN ('remove', 'undo', 'organize')
  OR NEW.state NOT IN ('planned', 'running', 'done', 'partial', 'cancelled', 'failed',
                       'undone', 'partially_undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown session kind or state');
END;

CREATE TRIGGER op_sessions_valid_update BEFORE UPDATE ON op_sessions
WHEN NEW.kind NOT IN ('remove', 'undo', 'organize')
  OR NEW.state NOT IN ('planned', 'running', 'done', 'partial', 'cancelled', 'failed',
                       'undone', 'partially_undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown session kind or state');
END;

CREATE TRIGGER operations_valid_insert BEFORE INSERT ON operations
WHEN NEW.action NOT IN ('remove', 'restore', 'move', 'copy')
  OR NEW.state NOT IN ('pending', 'done', 'failed', 'skipped', 'needs_attention', 'undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown operation action or state');
END;

CREATE TRIGGER operations_valid_update BEFORE UPDATE ON operations
WHEN NEW.action NOT IN ('remove', 'restore', 'move', 'copy')
  OR NEW.state NOT IN ('pending', 'done', 'failed', 'skipped', 'needs_attention', 'undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown operation action or state');
END;
