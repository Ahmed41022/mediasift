-- The operation log only knows these kinds, actions and states (docs/PLAN.md 1.6).
--
-- SQLite cannot add a CHECK constraint without rebuilding a table, and the log tables refuse
-- deletes, so triggers guard the values instead. A typo in code then fails loudly instead of
-- writing a state that recovery and undo would not recognise.

CREATE TRIGGER op_sessions_valid_insert BEFORE INSERT ON op_sessions
WHEN NEW.kind NOT IN ('remove', 'undo')
  OR NEW.state NOT IN ('planned', 'running', 'done', 'partial', 'cancelled', 'failed',
                       'undone', 'partially_undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown session kind or state');
END;

CREATE TRIGGER op_sessions_valid_update BEFORE UPDATE ON op_sessions
WHEN NEW.kind NOT IN ('remove', 'undo')
  OR NEW.state NOT IN ('planned', 'running', 'done', 'partial', 'cancelled', 'failed',
                       'undone', 'partially_undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown session kind or state');
END;

CREATE TRIGGER operations_valid_insert BEFORE INSERT ON operations
WHEN NEW.action NOT IN ('remove', 'restore')
  OR NEW.state NOT IN ('pending', 'done', 'failed', 'skipped', 'needs_attention', 'undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown operation action or state');
END;

CREATE TRIGGER operations_valid_update BEFORE UPDATE ON operations
WHEN NEW.action NOT IN ('remove', 'restore')
  OR NEW.state NOT IN ('pending', 'done', 'failed', 'skipped', 'needs_attention', 'undone')
BEGIN
  SELECT RAISE(ABORT, 'unknown operation action or state');
END;

-- What was carried out in a session, in order: undo walks it backwards.
CREATE INDEX operations_session_state ON operations (session_id, state, seq);

CREATE INDEX op_sessions_kind ON op_sessions (kind, id);
