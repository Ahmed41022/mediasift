"""Match runs, their groups, and the decisions about the files in them.

A file that was moved away, or that a scan does not find, stays a member of its groups and
keeps its decisions, so that both are back when the file is. So does a file whose content
changed since the search: what is there now was never compared. Until then nothing shows it:

- ``list_groups``, ``iter_groups``, ``get_group``, ``count_groups`` and ``tally`` know only
  members that are here (present, in a folder that is switched on, with the size and time they
  had when the group was stored), and only groups that these still make (the numbers are kept
  by ``groups_now``, the rules are in migration 0008);
- ``decisions`` and ``decisions_many`` leave out what was decided because of a file that is
  gone (see ``_LEFT_OVER``);
- the methods called ``stored_...`` give everything, for the planner: a file kept in any group,
  shown or not, must never be removed.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from mediasift.core.errors import LibraryError
from mediasift.core.types import Choice, DecisionSource, MatchGroup, MatchKind, MatchMember
from mediasift.db._util import PAGE_SIZE, chunked, clean_text, dump_json, load_json, marks, now
from mediasift.db.connection import Database

# Carry the user's decisions from older runs of a kind to the groups of the new run.
#
# Keep and undecided follow the file anywhere. Remove is followed only when the new group
# still holds another file of the old group that was not to be removed, that is, the reason
# the file could go. Otherwise the user would be taken to agree to losing it in favour of
# files never looked at. On disagreement between old groups, keeping wins.
_CARRY = """
INSERT INTO decisions (group_id, file_id, choice, source, reason)
SELECT nm.group_id, nm.file_id, od.choice, 'user', od.reason
FROM match_runs r
JOIN match_groups og ON og.run_id = r.id
JOIN decisions od ON od.group_id = og.id AND od.source = 'user'
JOIN match_members nm ON nm.file_id = od.file_id
JOIN match_groups ng ON ng.id = nm.group_id AND ng.run_id = :run
WHERE r.kind = :kind AND r.id <> :run
  AND (od.choice <> 'remove' OR EXISTS (
    SELECT 1 FROM match_members om
    JOIN match_members partner ON partner.group_id = nm.group_id AND partner.file_id = om.file_id
    LEFT JOIN decisions pd ON pd.group_id = om.group_id AND pd.file_id = om.file_id
    WHERE om.group_id = od.group_id AND om.file_id <> od.file_id
      AND coalesce(pd.choice, 'undecided') <> 'remove'))
ORDER BY CASE od.choice WHEN 'keep' THEN 0 WHEN 'undecided' THEN 1 ELSE 2 END, od.group_id DESC
ON CONFLICT DO NOTHING
"""

_GROUP_COLUMNS = "g.id, g.kind, g.confidence, g.here_bytes"
_STORED_COLUMNS = "g.id, g.kind, g.confidence, g.reclaimable_bytes"

# What makes the file "f" of the member "m" one that is here: the condition of members_here.
_HERE = (
    "f.status = 'present' AND f.size = m.size AND f.mtime_ns = m.mtime_ns"
    " AND f.edition = m.edition AND f.root_id IN (SELECT id FROM roots WHERE enabled = 1)"
)

# What still counts of the decisions of a group that lost members.
#
# suggestions: an automatic decision was made with a certain file to be kept. In exact groups
#   any kept file is as good as another. In the others a suggestion compared the files that go
#   with the ones that stay, so all of these must still be here. Tag hints keep nothing.
# removals: as in _CARRY, a user's "remove" needs another file that is not to be removed.
_LEFT_OVER = f"""
SELECT g.id, g.shown,
  g.kind = 'audio_tags' OR (
    coalesce(sum(f.id IS NOT NULL AND d.choice = 'keep'), 0) > 0
    AND (g.kind = 'exact' OR (
      count(*) = g.member_count
      AND coalesce(sum(f.id IS NULL AND d.choice = 'keep'), 0) = 0))) AS suggestions,
  sum(f.id IS NOT NULL AND coalesce(d.choice, 'undecided') <> 'remove') > 0 AS removals
FROM match_groups g
CROSS JOIN match_members m ON m.group_id = g.id
LEFT JOIN decisions d ON d.group_id = m.group_id AND d.file_id = m.file_id
LEFT JOIN files f ON f.id = m.file_id AND {_HERE}
WHERE {{which}} AND g.here_count < g.member_count
GROUP BY g.id
"""

_TALLY = f"""
WITH left_over AS MATERIALIZED ({_LEFT_OVER.format(which="g.kind = :kind AND g.shown = 1")})
SELECT count(DISTINCT d.group_id), coalesce(sum(d.choice = 'remove'), 0),
  coalesce(sum(CASE WHEN d.choice = 'remove' AND NOT (
    json_type(m.evidence, '$.hardlink_of') IS 'integer' AND (
      l.id IS NULL
      OR EXISTS (SELECT 1 FROM members_here h WHERE h.group_id = m.group_id
        AND h.file_id = json_extract(m.evidence, '$.hardlink_of'))
      OR EXISTS (SELECT 1 FROM members_here h WHERE h.group_id = m.group_id
        AND h.file_id < m.file_id AND json_extract(h.evidence, '$.hardlink_of')
          = json_extract(m.evidence, '$.hardlink_of')))
  ) THEN f.size END), 0)
FROM match_groups g
CROSS JOIN decisions d ON d.group_id = g.id
CROSS JOIN match_members m ON m.group_id = d.group_id AND m.file_id = d.file_id
CROSS JOIN files f ON f.id = d.file_id
LEFT JOIN left_over l ON g.here_count < g.member_count AND l.id = g.id
WHERE g.kind = :kind AND g.shown = 1 AND d.choice IN ('keep', 'remove')
  AND (l.id IS NULL OR (
    {_HERE} AND CASE d.source
      WHEN 'user' THEN d.choice = 'keep' OR l.removals ELSE l.suggestions END))
"""


@dataclass(frozen=True, slots=True)
class MatchRun:
    """One finished run of a matcher."""

    id: int
    kind: MatchKind
    matcher: str
    matcher_version: int
    params: Mapping[str, Any]
    created_at: str


@dataclass(frozen=True, slots=True)
class Decision:
    """What to do with one file of a group."""

    group_id: int
    file_id: int
    choice: Choice
    source: DecisionSource
    reason: str = ""


@dataclass(frozen=True, slots=True)
class GroupCursor:
    """Where a page of groups ended. Pass it to get the next page."""

    reclaimable_bytes: int
    group_id: int

    @classmethod
    def of(cls, group: MatchGroup) -> GroupCursor:
        """Cursor just after this group."""
        return cls(group.reclaimable_bytes, group.id)


class MatchesRepo:
    """Rows of the match_runs, match_groups, match_members and decisions tables."""

    def __init__(self, db: Database) -> None:
        self._db = db

    # --- runs ---

    def replace_run(
        self,
        kind: MatchKind,
        groups: Iterable[MatchGroup],
        *,
        matcher: str,
        matcher_version: int,
        params: Mapping[str, Any] | None = None,
    ) -> MatchRun:
        """Store the groups of a run and drop older runs of this kind, all or nothing.

        ``groups`` is consumed inside the transaction. User decisions are carried over (see
        _CARRY); automatic ones are not, they are cheap to make again.
        """
        with self._db.transaction():
            cursor = self._db.execute(
                "INSERT INTO match_runs (kind, matcher, matcher_version, params, state,"
                " created_at) VALUES (?, ?, ?, ?, 'running', ?)",
                (kind.value, matcher, matcher_version, dump_json(params or {}), now()),
            )
            run_id = cursor.lastrowid or 0
            for chunk in chunked(groups):
                self._add_groups(run_id, kind, chunk)
            # What was compared (see migration 0008).
            self._db.execute(
                "UPDATE match_members SET size = f.size, mtime_ns = f.mtime_ns,"
                " edition = f.edition FROM files f WHERE f.id = match_members.file_id"
                " AND match_members.group_id IN (SELECT id FROM match_groups WHERE run_id = ?)",
                (run_id,),
            )
            # A search takes only files that are here, but nothing makes a caller do so.
            self._db.execute(
                "INSERT OR IGNORE INTO stale_groups SELECT g.id FROM match_groups g"
                " WHERE g.run_id = ? AND g.member_count <>"
                " (SELECT count(*) FROM members_here h WHERE h.group_id = g.id)",
                (run_id,),
            )
            self._db.execute(_CARRY, {"run": run_id, "kind": kind.value})
            self._db.execute(
                "DELETE FROM match_runs WHERE kind = ? AND id <> ?", (kind.value, run_id)
            )
            self._db.execute("UPDATE match_runs SET state = 'done' WHERE id = ?", (run_id,))
            run = self.latest_run(kind)
        assert run is not None
        return run

    def _add_groups(self, run_id: int, kind: MatchKind, groups: list[MatchGroup]) -> None:
        members: list[tuple[Any, ...]] = []
        for group in groups:
            if group.kind is not kind:
                raise ValueError(f"a {group.kind} group in a {kind} run")
            if len(group.members) < 2:
                raise ValueError("a group needs at least two members")
            size, count = group.reclaimable_bytes, len(group.members)
            cursor = self._db.execute(
                "INSERT INTO match_groups (run_id, kind, confidence, reclaimable_bytes,"
                " member_count, here_bytes, here_count, shown) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                (run_id, kind.value, group.confidence, size, count, size, count),
            )
            group_id = cursor.lastrowid
            members.extend(
                (group_id, member.file_id, member.distance, dump_json(member.evidence))
                for member in group.members
            )
        self._db.executemany(
            "INSERT INTO match_members (group_id, file_id, distance, evidence) VALUES (?, ?, ?, ?)",
            members,
        )

    def latest_run(self, kind: MatchKind) -> MatchRun | None:
        """The stored run of a kind, if any."""
        row = self._db.execute(
            "SELECT id, matcher, matcher_version, params, created_at FROM match_runs"
            " WHERE kind = ? AND state = 'done' ORDER BY id DESC LIMIT 1",
            (kind.value,),
        ).fetchone()
        if row is None:
            return None
        run_id, matcher, version, params, created = row
        return MatchRun(run_id, kind, matcher, version, load_json(params), created)

    # --- groups ---

    def count_groups(self, kind: MatchKind | None = None) -> tuple[int, int]:
        """Number of groups and the bytes they could free."""
        where, params = _shown(kind)
        row = self._db.execute(
            f"SELECT count(*), coalesce(sum(g.here_bytes), 0) FROM match_groups g{where}", params
        ).fetchone()
        return row[0], row[1]

    def count_gone(self, kind: MatchKind) -> int:
        """Number of groups that were found but are not shown, as their files are gone."""
        row = self._db.execute(
            "SELECT count(*) FROM match_groups WHERE kind = ? AND shown = 0", (kind.value,)
        ).fetchone()
        return int(row[0])

    def list_groups(
        self,
        kind: MatchKind | None = None,
        *,
        limit: int = 100,
        after: GroupCursor | None = None,
    ) -> list[MatchGroup]:
        """A page of groups, the ones that free most first."""
        where, params = _shown(kind)
        if after is not None:
            # Redundant upper bound first, which lets the index skip to the page.
            where += " AND g.here_bytes <= :bytes AND (g.here_bytes < :bytes OR g.id > :group)"
            params.update(bytes=after.reclaimable_bytes, group=after.group_id)
        rows = self._db.execute(
            f"SELECT {_GROUP_COLUMNS} FROM match_groups g{where}"
            " ORDER BY g.here_bytes DESC, g.id LIMIT :limit",
            {**params, "limit": limit},
        ).fetchall()
        return self._with_members(rows, "members_here")

    def iter_groups(
        self, kind: MatchKind | None = None, *, page_size: int = PAGE_SIZE
    ) -> Iterator[MatchGroup]:
        """All groups in the order of ``list_groups``, a page at a time."""
        after = None
        while page := self.list_groups(kind, limit=page_size, after=after):
            yield from page
            after = GroupCursor.of(page[-1])

    def get_group(self, group_id: int) -> MatchGroup:
        """A group by id. Ids are never reused, so an outdated one is an error, and so is one
        that is not shown now."""
        rows = self._db.execute(
            f"SELECT {_GROUP_COLUMNS} FROM match_groups g WHERE g.id = ? AND g.shown = 1",
            (group_id,),
        ).fetchall()
        if not rows:
            self.stored_group(group_id)  # an unknown number is told apart
            raise LibraryError(
                f"group {group_id} is not shown now: too few of its files are still there and as "
                "they were. It comes back with them, by an undo or by a scan that finds them"
            )
        return self._with_members(rows, "members_here")[0]

    def stored_groups(self, kind: MatchKind) -> list[MatchGroup]:
        """Every group of a kind as it was found, by id: gone members and groups too."""
        rows = self._db.execute(
            f"SELECT {_STORED_COLUMNS} FROM match_groups g WHERE g.kind = ? ORDER BY g.id",
            (kind.value,),
        ).fetchall()
        return self._with_members(rows, "match_members")

    def stored_group(self, group_id: int) -> MatchGroup:
        """A group by id as it was found, with the members that are gone."""
        rows = self._db.execute(
            f"SELECT {_STORED_COLUMNS} FROM match_groups g WHERE g.id = ?", (group_id,)
        ).fetchall()
        if not rows:
            raise LibraryError(f"there is no group with number {group_id}")
        return self._with_members(rows, "match_members")[0]

    def shown(self, group_ids: Iterable[int]) -> set[int]:
        """Those of the groups that are shown now."""
        found: set[int] = set()
        for ids in chunked(group_ids):
            where = f"shown = 1 AND id IN ({marks(len(ids))})"
            rows = self._db.execute(f"SELECT id FROM match_groups WHERE {where}", ids)
            found.update(row[0] for row in rows.fetchall())
        return found

    def groups_of_file(self, file_id: int) -> list[int]:
        """Ids of the stored groups a file is in, whether they are shown or not."""
        rows = self._db.execute(
            "SELECT group_id FROM match_members WHERE file_id = ? ORDER BY group_id", (file_id,)
        ).fetchall()
        return [row[0] for row in rows]

    def _with_members(self, rows: list[tuple[Any, ...]], source: str) -> list[MatchGroup]:
        """The groups with the members in the table or view ``source``."""
        members: dict[int, list[MatchMember]] = {row[0]: [] for row in rows}
        for ids in chunked(members):
            found = self._db.execute(
                f"SELECT group_id, file_id, distance, evidence FROM {source}"
                f" WHERE group_id IN ({marks(len(ids))}) ORDER BY group_id, distance, file_id",
                ids,
            )
            for group_id, file_id, distance, evidence in found.fetchall():
                members[group_id].append(MatchMember(file_id, distance, load_json(evidence)))
        return [
            MatchGroup(
                kind=MatchKind(kind),
                members=tuple(_named_again(members[group_id])),
                confidence=confidence,
                reclaimable_bytes=reclaimable,
                id=group_id,
            )
            for group_id, kind, confidence, reclaimable in rows
        ]

    # --- decisions ---

    def tally(self, kind: MatchKind) -> tuple[int, int, int]:
        """Over all groups of a kind: how many have a file to keep or to remove, how many files
        are to be removed, and their bytes. Another name of a hard-linked file has none, as
        removing it frees nothing.
        """
        row = self._db.execute(_TALLY, {"kind": kind.value}).fetchone()
        return row[0], row[1], row[2]

    def set_decisions(self, decisions: Iterable[Decision]) -> int:
        """Store decisions. An automatic one never replaces the user's.

        Returns the number stored. Whether a group keeps a file is checked when planning.
        """
        rows = (
            (d.group_id, d.file_id, d.choice.value, d.source.value, clean_text(d.reason))
            for d in decisions
        )
        with self._db.transaction():
            try:
                return self._db.executemany(
                    "INSERT INTO decisions (group_id, file_id, choice, source, reason)"
                    " VALUES (?, ?, ?, ?, ?)"
                    " ON CONFLICT (group_id, file_id) DO UPDATE SET choice = excluded.choice,"
                    " source = excluded.source, reason = excluded.reason"
                    " WHERE excluded.source = 'user' OR decisions.source = 'auto'",
                    rows,
                )
            except sqlite3.IntegrityError as exc:
                raise LibraryError("a decision is about a file that is not in the group") from exc

    def decisions(self, group_id: int) -> dict[int, Decision]:
        """Decisions of a group by file id. Files without one are left out."""
        return self.decisions_many([group_id]).get(group_id, {})

    def decisions_many(self, group_ids: Iterable[int]) -> dict[int, dict[int, Decision]]:
        """The decisions that count now, by group id and file id: in groups that are shown,
        about files that are here, and not made because of one that is gone."""
        ids = list(group_ids)
        found = self.stored_decisions(ids)
        for some in chunked(ids):
            where = f"g.id IN ({marks(len(some))})"
            left = self._db.execute(_LEFT_OVER.format(which=where), some).fetchall()
            members = self.members_here(row[0] for row in left if row[1] and row[0] in found)
            for group_id, _, suggestions, removals in left:
                if group_id not in found:
                    continue
                here = members.get(group_id, ())
                found[group_id] = {
                    d.file_id: d
                    for d in found[group_id].values()
                    if d.file_id in here
                    and (
                        (d.choice is not Choice.REMOVE or removals)
                        if d.source is DecisionSource.USER
                        else suggestions
                    )
                }
        return {group_id: made for group_id, made in found.items() if made}

    def members_here(self, group_ids: Iterable[int]) -> dict[int, set[int]]:
        """The members that are here of each stored group, shown or not."""
        found: dict[int, set[int]] = {}
        for ids in chunked(group_ids):
            where = f"group_id IN ({marks(len(ids))})"
            rows = self._db.execute(
                f"SELECT group_id, file_id FROM members_here WHERE {where}", ids
            )
            for group_id, file_id in rows.fetchall():
                found.setdefault(group_id, set()).add(file_id)
        return found

    def stored_decisions(self, group_ids: Iterable[int]) -> dict[int, dict[int, Decision]]:
        """Every decision by group id and file id, whether it counts now or not."""
        found: dict[int, dict[int, Decision]] = {}
        for ids in chunked(group_ids):
            rows = self._db.execute(
                "SELECT group_id, file_id, choice, source, reason FROM decisions"
                f" WHERE group_id IN ({marks(len(ids))})",
                ids,
            )
            for group_id, file_id, choice, source, reason in rows.fetchall():
                found.setdefault(group_id, {})[file_id] = Decision(
                    group_id, file_id, Choice(choice), DecisionSource(source), reason
                )
        return found

    def clear_decisions(
        self,
        *,
        kind: MatchKind | None = None,
        group_id: int | None = None,
        file_id: int | None = None,
        source: DecisionSource | None = None,
    ) -> int:
        """Forget the stored decisions that match every given condition. Return how many."""
        conditions = {
            "group_id IN (SELECT id FROM match_groups WHERE kind = ?)": kind,
            "group_id = ?": group_id,
            "file_id = ?": file_id,
            "source = ?": source,
        }
        used = {sql: value for sql, value in conditions.items() if value is not None}
        where = f" WHERE {' AND '.join(used)}" if used else ""
        with self._db.transaction():
            cursor = self._db.execute(f"DELETE FROM decisions{where}", list(used.values()))
            return cursor.rowcount


def _shown(kind: MatchKind | None) -> tuple[str, dict[str, Any]]:
    where = " WHERE g.shown = 1"
    return (where, {}) if kind is None else (f"{where} AND g.kind = :kind", {"kind": kind.value})


def _named_again(members: list[MatchMember]) -> list[MatchMember]:
    """The members with every other name of a file told of a name that is among them.

    An exact group notes the first name of a hard-linked file with the others. When that one is
    gone, the first of the names left takes its place, as in a new search.
    """
    known = {member.file_id for member in members}
    first: dict[int, int] = {}
    found = []
    for member in members:
        owner = member.evidence.get("hardlink_of")
        if isinstance(owner, int) and owner not in known:
            name = first.setdefault(owner, member.file_id)
            rest = {k: v for k, v in member.evidence.items() if k != "hardlink_of"}
            evidence = rest if name == member.file_id else {**rest, "hardlink_of": name}
            member = MatchMember(member.file_id, member.distance, evidence)
        found.append(member)
    return found
