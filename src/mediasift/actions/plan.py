"""Decisions become an immutable plan. A dry run is the plan itself; nothing here writes.

What the plan refuses, with a warning each:

* a group in which no file is kept among present files of enabled roots (``no_keeper``);
* what was decided with files that are gone since, although a file is still kept (``outdated``):
  everything in a group that is not shown any more, such as the clips of a video that is gone,
  and what was suggested because of a kept file that is gone, as the file that would go was not
  weighed against the other one (between exact copies it makes no difference which is kept);
* a file to be removed in one group and kept in another (``conflicting_decisions``): it is
  kept, and still counts as a keeper where it was chosen as one. A keeper is therefore never
  removed by the same plan, so no chain "a goes because of b, b goes because of c" can form;
* files not present, in disabled or read-only roots, or without a full hash;
* a file whose size or time is not that of the file that was compared (``changed``), whoever
  marked it: nobody ever compared what is there now. A kept file like that counts as gone;
* a file that is a hard link of one of its keepers (``hardlink_of_keeper``): it is the same
  file, removing that name would only lose a name;
* a name of a file that keeps another name the plan does not remove (``hardlink_name``): it
  frees nothing. ``hard_link_names=True`` plans it anyway, freeing 0 bytes;
* the motion part of a Live Photo (``match.pairs``) while its still stays (``pair_part``):
  removing the photo removes both;
* a Live Photo's still whose motion part is kept by a decision in any group (``pair_kept``);
* a Live Photo's still whose motion part cannot go with it (``pair_incomplete``): the motion
  part failed a check, which has its own warning.

A plan never removes half a Live Photo. Removing the still also plans its motion part (one more
item, in the same session, with the still's keepers and their own motion parts as keepers,
``goes_with`` naming the still); a motion part that its own group already removes is planned
once. When a still is saved twice (HEIC and JPEG beside one movie), the movie goes with the
last of them. Both halves are checked on disk while planning (``changed``, ``file_read_only``
and the other codes of ``checks.check_location``), so that a dry run already shows what a run
would refuse. The motion part is ordered right after its still; the executor treats a still and
the items that go with it as one unit (checked together, taken back together).

Edited copies are ordinary files here; suggestions keep both halves (``match.decisions``).

Space freed counts each file on disk once, however many of its names go.

The plan looks at every stored group and decision, also at those that are not shown because
files of theirs are gone (``db.matches``): what a decision keeps anywhere is not removed.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeVar

from mediasift.actions import checks
from mediasift.actions.backends import BACKENDS, RemovalBackend, for_setting
from mediasift.actions.checks import KnownFile
from mediasift.core import paths
from mediasift.core.config import Settings
from mediasift.core.errors import MediaSiftError, SafetyError
from mediasift.core.types import (
    Choice,
    DecisionSource,
    FileRecord,
    FileStatus,
    MatchGroup,
    MatchKind,
    Root,
)
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.matches import Decision, MatchesRepo
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import JobContext
from mediasift.match.exact import ensure_full_hashes
from mediasift.match.pairs import PairKind, pairs_near

BackendFactory = Callable[[str], RemovalBackend]

# Destinations in a plan are previews: the executor plans each one again right before moving.
PREVIEW_SESSION = "preview"

Identity = tuple[int, int] | tuple[str, int]

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class PlanWarning:
    """Something the plan will not do, and why. ``code`` is short and stable."""

    code: str
    message: str
    group_id: int | None = None
    file_id: int | None = None


@dataclass(frozen=True, slots=True)
class PlanItem:
    """One file to remove, the files kept instead, and where it would go.

    ``goes_with`` is the id of the Live Photo still that a motion part is removed with;
    ``reason`` says why an item that no decision asked for is in the plan.
    """

    file: FileRecord
    full_hash: bytes
    keepers: tuple[KnownFile, ...]
    root: Root
    group_id: int
    backend: str
    destination: Path
    frees: int
    goes_with: int | None = None
    reason: str = ""

    @property
    def known(self) -> KnownFile:
        """The file as the library knows it, for ``checks.check_item``."""
        return KnownFile(self.file, self.full_hash)


@dataclass(frozen=True, slots=True)
class ActionPlan:
    """What applying the decisions would do. Deterministic for the same index."""

    kind: MatchKind
    backend: str
    items: tuple[PlanItem, ...]
    warnings: tuple[PlanWarning, ...] = ()
    refused_groups: tuple[int, ...] = ()
    groups: int = 0
    bytes_freed: int = 0

    @property
    def file_count(self) -> int:
        return len(self.items)


@dataclass(slots=True)
class _Candidate:
    record: FileRecord
    root: Root
    group_id: int
    keepers: dict[int, FileRecord] = field(default_factory=dict)
    goes_with: int | None = None
    reason: str = ""


@dataclass(slots=True)
class _Builder:
    warnings: list[PlanWarning] = field(default_factory=list)
    refused: list[int] = field(default_factory=list)

    def warn(
        self, code: str, message: str, group_id: int | None = None, file_id: int | None = None
    ) -> None:
        self.warnings.append(PlanWarning(code, message, group_id, file_id))


def build_plan(
    db: Database,
    *,
    kind: MatchKind = MatchKind.EXACT,
    group_ids: Iterable[int] | None = None,
    backend_name: str | None = None,
    settings: Settings | None = None,
    job: JobContext | None = None,
    backends: BackendFactory = BACKENDS.get,
    hard_link_names: bool = False,
) -> ActionPlan:
    """Plan the removals that the stored decisions ask for.

    Only ``remove`` decisions act. ``backend_name`` defaults to the ``actions.backend``
    setting. Full hashes come from the index and are computed where lacking (reading files,
    never changing them).
    """
    settings = settings or Settings()
    name = backend_name or for_setting(settings.actions.backend).name
    backend = backends(name)
    job = job or JobContext()
    builder = _Builder()
    groups = _groups(db, kind, group_ids, builder)
    candidates = _candidates(db, groups, builder)
    live = _with_motion_parts(db, candidates, builder)
    hashes = _hashes(db, candidates, job, settings)
    verified = live.whole(_verified(candidates, hashes, kind, builder), _record_id, builder)
    freeing = live.whole(_with_hard_links(verified, builder, hard_link_names), _freeing_id, builder)
    planned = live.whole(_with_destinations(freeing, backend, builder), _item_id, builder)
    planned.sort(key=live.order)
    builder.warnings.sort(key=lambda w: (w.group_id or 0, w.file_id or 0, w.code))
    return ActionPlan(
        kind=kind,
        backend=name,
        items=tuple(planned),
        warnings=tuple(builder.warnings),
        refused_groups=tuple(sorted(set(builder.refused))),
        groups=len({item.group_id for item in planned}),
        bytes_freed=sum(item.frees for item in planned),
    )


# --- groups and decisions -----------------------------------------------------------


def _groups(
    db: Database, kind: MatchKind, group_ids: Iterable[int] | None, builder: _Builder
) -> list[tuple[MatchGroup, dict[int, Decision]]]:
    """Groups with at least one ``remove`` decision, by id."""
    matches = MatchesRepo(db)
    if group_ids is None:
        chosen = matches.stored_groups(kind)
    else:
        chosen = []
        for group in (matches.stored_group(group_id) for group_id in sorted(set(group_ids))):
            if group.kind is kind:
                chosen.append(group)
            else:
                builder.warn("wrong_kind", f"group {group.id} is not a {kind} group", group.id)
    decisions = matches.stored_decisions(group.id for group in chosen)
    found = []
    for group in sorted(chosen, key=lambda g: g.id):
        decided = decisions.get(group.id, {})
        if any(d.choice is Choice.REMOVE for d in decided.values()):
            found.append((group, decided))
    return found


def _candidates(
    db: Database,
    groups: list[tuple[MatchGroup, dict[int, Decision]]],
    builder: _Builder,
) -> dict[int, _Candidate]:
    files = FilesRepo(db).get_many(m.file_id for group, _ in groups for m in group.members)
    roots = {root.id: root for root in RootsRepo(db).list()}
    conflicts = _conflicts(groups, builder)
    matches = MatchesRepo(db)
    shown = matches.shown(group.id for group, _ in groups)
    compared = matches.members_here(group.id for group, _ in groups)
    valid = matches.decisions_many(shown)
    found: dict[int, _Candidate] = {}
    for group, decided in groups:
        here = compared.get(group.id, set())
        removes = [
            file_id
            for file_id, decision in sorted(decided.items())
            if decision.choice is Choice.REMOVE
            and file_id not in conflicts
            and _may_go(files.get(file_id), file_id in here, roots, group.id, builder)
        ]
        kept = [i for i, d in sorted(decided.items()) if d.choice is Choice.KEEP]
        keepers = {file_id: files[file_id] for file_id in kept if file_id in here}
        if not removes:
            continue
        if not keepers:
            changed = any(_is_usable(files.get(file_id), roots) for file_id in kept)
            _refuse(group.id, [files[i] for i in removes if i in files], changed, builder)
            continue
        outdated = {
            file_id
            for file_id in removes
            if file_id in here  # the others have warnings of their own
            and _outdated(decided[file_id], group.id in shown, valid)
        }
        if outdated:
            builder.refused.append(group.id)
            builder.warn(
                "outdated",
                f"group {group.id} was decided with files that are gone or changed since; search "
                "or suggest again to decide about the others",
                group.id,
            )
        for file_id in removes:
            if file_id in outdated:
                continue
            candidate = _candidate(files.get(file_id), roots, group.id, file_id, builder)
            if candidate is not None:
                found.setdefault(file_id, candidate).keepers.update(keepers)
    return found


def _may_go(
    record: FileRecord | None,
    here: bool,
    roots: dict[int, Root],
    group_id: int,
    builder: _Builder,
) -> bool:
    """False for a file that is not the one the group is about, whoever marked it.

    One that is gone (removed already, or not found by the last scan) needs no word. Others that
    cannot go are left to ``_candidate``, which says why.
    """
    if record is not None and record.status is FileStatus.MISSING:
        return False
    if here or record is None or not _is_usable(record, roots):
        return True
    shown = paths.display_path(record.path)
    message = f"{shown} has changed since it was compared; search again"
    builder.warn("changed", message, group_id, record.id)
    return False


def _refuse(group_id: int, removes: list[FileRecord], changed: bool, builder: _Builder) -> None:
    """Nothing goes from a group without a kept file; ``changed``: one is there, but it is not
    what was compared any more."""
    builder.refused.append(group_id)
    if changed:
        for record in removes:
            builder.warn(*_unverifiable(record), group_id, record.id)
        return
    builder.warn(
        "no_keeper",
        f"group {group_id} keeps no present file of an enabled folder; nothing in it is removed",
        group_id,
    )


def _outdated(decision: Decision, shown: bool, valid: Mapping[int, Mapping[int, Decision]]) -> bool:
    """Whether a "remove" does not count any more, as files it was made with are gone."""
    if decision.source is DecisionSource.USER:
        return not shown
    return decision.file_id not in valid.get(decision.group_id, {})


def _conflicts(groups: list[tuple[MatchGroup, dict[int, Decision]]], builder: _Builder) -> set[int]:
    choices: dict[int, set[Choice]] = defaultdict(set)
    for _, decided in groups:
        for file_id, decision in decided.items():
            choices[file_id].add(decision.choice)
    conflicts = {
        file_id for file_id, made in choices.items() if {Choice.KEEP, Choice.REMOVE} <= made
    }
    for file_id in sorted(conflicts):
        builder.warn(
            "conflicting_decisions",
            f"file {file_id} is to be kept in one group and removed in another; it is kept",
            file_id=file_id,
        )
    return conflicts


def _unverifiable(record: FileRecord) -> tuple[str, str]:
    shown = paths.display_path(record.path)
    return (
        "keeper_unverifiable",
        f"no file kept instead of {shown} could be confirmed as a copy of it",
    )


def _is_usable(record: FileRecord | None, roots: dict[int, Root]) -> bool:
    if record is None or record.status is not FileStatus.PRESENT:
        return False
    root = roots.get(record.root_id)
    return root is not None and root.enabled


def _candidate(
    record: FileRecord | None,
    roots: dict[int, Root],
    group_id: int,
    file_id: int,
    builder: _Builder,
) -> _Candidate | None:
    if record is None:
        builder.warn("unknown_file", f"file {file_id} is not in the library", group_id, file_id)
        return None
    shown = paths.display_path(record.path)
    root = roots.get(record.root_id)
    if record.status is not FileStatus.PRESENT:
        builder.warn(
            "not_present", f"{shown} is marked as {record.status.value}", group_id, file_id
        )
    elif root is None or not root.enabled:
        builder.warn("root_disabled", f"the folder of {shown} is disabled", group_id, file_id)
    elif root.read_only:
        builder.warn("root_read_only", f"the folder of {shown} is read-only", group_id, file_id)
    else:
        return _Candidate(record, root, group_id)
    return None


# --- hashes -------------------------------------------------------------------------


def _hashes(
    db: Database, candidates: dict[int, _Candidate], job: JobContext, settings: Settings
) -> dict[int, bytes]:
    wanted = set(candidates)
    for candidate in candidates.values():
        wanted.update(candidate.keepers)
    if not wanted:
        return {}
    return ensure_full_hashes(db, sorted(wanted), job, workers=settings.jobs.workers).values


@dataclass(frozen=True, slots=True)
class _Verified:
    record: FileRecord
    root: Root
    group_id: int
    full_hash: bytes
    keepers: tuple[KnownFile, ...]
    goes_with: int | None = None
    reason: str = ""


def _verified(
    candidates: dict[int, _Candidate],
    hashes: dict[int, bytes],
    kind: MatchKind,
    builder: _Builder,
) -> list[_Verified]:
    found = []
    for file_id, candidate in sorted(candidates.items()):
        shown = paths.display_path(candidate.record.path)
        digest = hashes.get(file_id)
        if digest is None:
            builder.warn("no_hash", f"{shown} could not be hashed", candidate.group_id, file_id)
            continue
        keepers = tuple(
            KnownFile(record, hashes[keeper_id])
            for keeper_id, record in sorted(candidate.keepers.items())
            if keeper_id in hashes and (kind is not MatchKind.EXACT or hashes[keeper_id] == digest)
        )
        if not keepers:
            builder.warn(*_unverifiable(candidate.record), candidate.group_id, file_id)
            continue
        found.append(
            _Verified(
                candidate.record,
                candidate.root,
                candidate.group_id,
                digest,
                keepers,
                candidate.goes_with,
                candidate.reason,
            )
        )
    return found


# --- hard links ---------------------------------------------------------------------


def _identity(record: FileRecord) -> Identity:
    sig = record.signature
    return (sig.dev, sig.inode) if sig.inode else ("file", record.id)


def _with_hard_links(
    items: list[_Verified], builder: _Builder, hard_link_names: bool
) -> list[tuple[_Verified, int]]:
    """Items with the bytes each one frees."""
    kept = []
    for item in items:
        same = [k for k in item.keepers if _identity(k.record) == _identity(item.record)]
        if same:
            builder.warn(
                "hardlink_of_keeper",
                f"{paths.display_path(item.record.path)} is another name of the kept file "
                f"{paths.display_path(same[0].record.path)}",
                item.group_id,
                item.record.id,
            )
        else:
            kept.append(item)
    names: dict[Identity, list[_Verified]] = defaultdict(list)
    for item in kept:
        names[_identity(item.record)].append(item)
    found = []
    for identity, items_of_file in names.items():
        links = max(item.record.signature.nlink for item in items_of_file)
        whole = isinstance(identity[0], str) or len(items_of_file) >= links
        for index, item in enumerate(items_of_file):
            if whole:
                found.append((item, item.record.signature.size if index == 0 else 0))
                continue
            if hard_link_names:
                found.append((item, 0))
                continue
            builder.warn(
                "hardlink_name",
                f"{paths.display_path(item.record.path)} has other names that stay, so removing "
                "it frees no space",
                item.group_id,
                item.record.id,
            )
    return found


# --- destinations -------------------------------------------------------------------


def _with_destinations(
    items: list[tuple[_Verified, int]], backend: RemovalBackend, builder: _Builder
) -> list[PlanItem]:
    found = []
    for item, frees in items:
        try:
            planned = backend.plan_destination(item.record.path, item.root, PREVIEW_SESSION)
        except MediaSiftError as exc:
            builder.warn("no_destination", str(exc), item.group_id, item.record.id)
            continue
        found.append(
            PlanItem(
                file=item.record,
                full_hash=item.full_hash,
                keepers=item.keepers,
                root=item.root,
                group_id=item.group_id,
                backend=backend.name,
                destination=planned.dst,
                frees=frees,
                goes_with=item.goes_with,
                reason=item.reason,
            )
        )
    return found


# --- Live Photos --------------------------------------------------------------------


def _record_id(item: _Verified) -> int:
    return item.record.id


def _freeing_id(item: tuple[_Verified, int]) -> int:
    return item[0].record.id


def _item_id(item: PlanItem) -> int:
    return item.file.id


@dataclass(slots=True)
class _LivePhotos:
    """The Live Photos a plan touches: each motion part with its stills.

    ``pulled`` are the motion parts no decision asked to remove: dropping one of them needs no
    warning of its own.
    """

    stills_of: dict[int, frozenset[int]] = field(default_factory=dict)
    records: dict[int, FileRecord] = field(default_factory=dict)
    groups: dict[int, int] = field(default_factory=dict)
    pulled: set[int] = field(default_factory=set)

    def whole(self, items: list[T], key: Callable[[T], int], builder: _Builder) -> list[T]:
        """``items`` without the ones that would leave half a Live Photo behind."""
        dropped = self.settle({key(item) for item in items}, builder)
        return [item for item in items if key(item) not in dropped]

    def settle(
        self, ids: set[int], builder: _Builder, kept: frozenset[int] = frozenset()
    ) -> set[int]:
        """Take out of ``ids`` what would break a pair, saying why; returns what was taken.

        A motion part goes exactly when all its stills go. Repeated until nothing changes,
        because a still saved twice links two pairs.
        """
        dropped: set[int] = set()
        changed = True
        while changed:
            changed = False
            for motion, stills in sorted(self.stills_of.items()):
                if motion in ids and not stills <= ids:
                    ids.discard(motion)
                    dropped.add(motion)
                    self._warn_part(motion, stills - ids, builder)
                    changed = True
                elif motion not in ids and stills <= ids:
                    ids.difference_update(stills)
                    dropped.update(stills)
                    self._warn_still(stills, motion, motion in kept, builder)
                    changed = True
        return dropped

    def order(self, item: PlanItem) -> tuple[int, bytes, int]:
        """Sort key of the plan: by place, with a motion part right after its stills."""
        stills = self.stills_of.get(item.file.id)
        if stills:
            last = self.records[self.last_still(stills)]
            return item.root.id, paths.path_to_bytes(last.rel_path), 1
        return item.root.id, paths.path_to_bytes(item.file.rel_path), 0

    def last_still(self, stills: frozenset[int]) -> int:
        """The still a motion part goes with, and is ordered after: the last by name."""
        return max(stills, key=lambda s: (paths.path_to_bytes(self.records[s].rel_path), s))

    def name(self, file_id: int) -> str:
        return paths.display_path(self.records[file_id].path)

    def _warn_part(self, motion: int, staying: frozenset[int], builder: _Builder) -> None:
        if motion in self.pulled:
            return
        builder.warn(
            "pair_part",
            f"{self.name(motion)} is part of the Live Photo {self.name(min(staying))}; remove "
            "the photo to remove both",
            self.groups.get(motion),
            motion,
        )

    def _warn_still(
        self, stills: frozenset[int], motion: int, kept: bool, builder: _Builder
    ) -> None:
        for still in sorted(stills):
            if kept:
                code, why = "pair_kept", "is kept"
            else:
                code, why = "pair_incomplete", "cannot be removed with it"
            builder.warn(
                code,
                f"{self.name(still)} stays: its Live Photo motion part {self.name(motion)} {why}",
                self.groups.get(still),
                still,
            )


def _with_motion_parts(
    db: Database, candidates: dict[int, _Candidate], builder: _Builder
) -> _LivePhotos:
    """Add the motion part of every Live Photo whose stills all go; drop what would split one.

    Changes ``candidates`` in place and returns what later stages need to keep pairs whole.
    """
    keepers = {keeper for candidate in candidates.values() for keeper in candidate.keepers}
    pairs = [
        pair
        for pair in pairs_near(db, candidates.keys() | keepers)
        if pair.kind is PairKind.LIVE_PHOTO
    ]
    stills_of: dict[int, set[int]] = defaultdict(set)
    motions_of: dict[int, set[int]] = defaultdict(set)
    for pair in pairs:
        stills_of[pair.second].add(pair.first)
        motions_of[pair.first].add(pair.second)
    touched = {
        motion: frozenset(stills)
        for motion, stills in stills_of.items()
        if motion in candidates or stills & candidates.keys()
    }
    live = _LivePhotos(touched, FilesRepo(db).get_many(stills_of.keys() | motions_of.keys()))
    wanted = [m for m, s in touched.items() if m not in candidates and s <= candidates.keys()]
    kept = _kept_by_decision(db, wanted)
    for motion in sorted(set(wanted) - kept):
        _pull(motion, touched[motion], candidates, motions_of, live)
    for motion, stills in touched.items():
        if motion in candidates and stills <= candidates.keys():
            candidates[motion].goes_with = live.last_still(stills)
    live.groups = {file_id: candidate.group_id for file_id, candidate in candidates.items()}
    _check_halves(candidates, touched, builder)
    ids = set(candidates)
    for file_id in live.settle(ids, builder, frozenset(kept)):
        candidates.pop(file_id, None)
    return live


def _pull(
    motion: int,
    stills: frozenset[int],
    candidates: dict[int, _Candidate],
    motions_of: Mapping[int, set[int]],
    live: _LivePhotos,
) -> None:
    """Plan a motion part with its stills: kept instead are their keepers and those keepers'
    own motion parts (in an exact plan only an exact copy of the movie counts)."""
    first = candidates[live.last_still(stills)]
    keepers: dict[int, FileRecord] = {}
    for still in sorted(stills):
        for keeper_id, record in candidates[still].keepers.items():
            keepers[keeper_id] = record
            for own in motions_of.get(keeper_id, ()):
                keepers[own] = live.records[own]
    candidates[motion] = _Candidate(
        live.records[motion],
        first.root,
        first.group_id,
        keepers,
        goes_with=first.record.id,
        reason=f"motion part of the Live Photo {live.name(first.record.id)}: it goes with the "
        "photo",
    )
    live.pulled.add(motion)


def _kept_by_decision(db: Database, file_ids: Iterable[int]) -> set[int]:
    """The files that a decision in any group keeps."""
    matches = MatchesRepo(db)
    groups = {file_id: matches.groups_of_file(file_id) for file_id in file_ids}
    decided = matches.stored_decisions({g for ids in groups.values() for g in ids})
    return {
        file_id
        for file_id, ids in groups.items()
        for group_id in ids
        if (made := decided.get(group_id, {}).get(file_id)) is not None
        and made.choice is Choice.KEEP
    }


def _check_halves(
    candidates: dict[int, _Candidate], touched: Mapping[int, frozenset[int]], builder: _Builder
) -> None:
    """Check both halves of a pair on disk now, without reading them (see the module notes)."""
    halves = set(touched).union(*touched.values()) & candidates.keys()
    roots = {candidate.root.id: candidate.root for candidate in candidates.values()}
    for file_id in sorted(halves):
        candidate = candidates[file_id]
        try:
            _expect_as_scanned(candidate.record, roots)
        except SafetyError as exc:
            builder.warn(exc.code, str(exc), candidate.group_id, file_id)
            del candidates[file_id]


def _expect_as_scanned(record: FileRecord, roots: dict[int, Root]) -> None:
    """Raise ``SafetyError`` unless the file may be moved and is as the index recorded it."""
    try:
        _, current = checks.check_location(record, roots)
    except SafetyError:
        raise
    except MediaSiftError as exc:
        raise SafetyError(str(exc), code="unsupported") from exc
    recorded = record.signature
    same = not recorded.inode or current.same_file(recorded)
    if not (same and current.same_content_state(recorded)):
        raise SafetyError(
            f"{paths.display_path(record.path)} has changed since it was scanned", code="changed"
        )
