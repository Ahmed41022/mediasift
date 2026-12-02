-- Import (docs/PLAN.md phase 5) copies new files from a source outside the library into it.
--
-- A new session kind, 'import', and a new action, 'import': a verified copy of a file that
-- is not in the library. It is not a 'copy': recovering or undoing a copy needs its original,
-- which for an import is on a card or a phone that may be gone by then. The triggers of 0004
-- are replaced by the same triggers with the new values added. Nothing else changes.

DROP TRIGGER op_sessions_valid_insert;
DROP TRIGGER op_sessions_valid_update;
DROP TRIGGER operations_valid_insert;
DROP TRIGGER operations_valid_update;

CREATE TRIGGER op_sessions_valid_insert BEFORE INSERT ON op_sessions
WHEN NEW.kind NOT IN ('remove', 'undo', 'organize', 'import')
  OR NEW.state NOT IN ('planned', 'running', 'done', 'partial', 'cancelled', 'failed',
                       'undone', 'partially_undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown session kind or state');
END;

CREATE TRIGGER op_sessions_valid_update BEFORE UPDATE ON op_sessions
WHEN NEW.kind NOT IN ('remove', 'undo', 'organize', 'import')
  OR NEW.state NOT IN ('planned', 'running', 'done', 'partial', 'cancelled', 'failed',
                       'undone', 'partially_undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown session kind or state');
END;

CREATE TRIGGER operations_valid_insert BEFORE INSERT ON operations
WHEN NEW.action NOT IN ('remove', 'restore', 'move', 'copy', 'import')
  OR NEW.state NOT IN ('pending', 'done', 'failed', 'skipped', 'needs_attention', 'undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown operation action or state');
END;

CREATE TRIGGER operations_valid_update BEFORE UPDATE ON operations
WHEN NEW.action NOT IN ('remove', 'restore', 'move', 'copy', 'import')
  OR NEW.state NOT IN ('pending', 'done', 'failed', 'skipped', 'needs_attention', 'undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown operation action or state');
END;
