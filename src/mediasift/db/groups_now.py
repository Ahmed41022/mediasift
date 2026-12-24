"""The numbers of the match groups whose files came or went, counted again.

``match_groups`` says how many members of a group are here now, what they could free and
whether the group is still shown. The rules are in the view ``stale_groups_now``
(``migrations/0008_groups_now.sql``), so that an upgrade and a running program cannot disagree.
Triggers on ``files`` and ``roots`` note which groups to look at, whatever changed a file: an
apply, an undo, a scan, the recovery after a crash. ``Database.transaction`` calls
:func:`count_again` as the last thing before it commits, once for all the files it changed.
"""

from __future__ import annotations

import sqlite3

_COUNT = """
UPDATE match_groups SET here_count = n.here, here_bytes = n.bytes, shown = n.shown
FROM stale_groups_now n WHERE n.id = match_groups.id
"""


def is_known(conn: sqlite3.Connection) -> bool:
    """False for a library whose schema is older than these numbers."""
    found = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'stale_groups_now'").fetchone()
    return found is not None


def count_again(conn: sqlite3.Connection) -> None:
    """Count the groups that were noted, if any. For inside a transaction."""
    if _any_noted(conn):
        conn.execute(_COUNT)
        conn.execute("DELETE FROM stale_groups")


def repair(conn: sqlite3.Connection) -> None:
    """Count what is still noted when a library is opened.

    ``Database.transaction`` leaves nothing, not even in a crash. Only a statement outside a
    transaction does, such as one by another program.
    """
    if not is_known(conn) or not _any_noted(conn):
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        count_again(conn)
        conn.execute("COMMIT")
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")


def _any_noted(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM stale_groups LIMIT 1").fetchone() is not None
