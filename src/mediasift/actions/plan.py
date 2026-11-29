"""Decisions become an immutable plan. A dry run is the plan itself; nothing here writes.

What the plan refuses, with a warning each:

* a group in which no file is kept among present files of enabled roots (``no_keeper``);
* a file to be removed in one group and kept in another (``conflicting_decisions``): it is
  kept, and still counts as a keeper where it was chosen as one. A keeper is therefore never
  removed by the same plan, so no chain "a goes because of b, b goes because of c" can form;
* files not present, in disabled or read-only roots, or without a full hash;
* a file that is a hard link of one of its keepers (``hardlink_of_keeper``): it is the same
  file, removing that name would only lose a name;
* a name of a file that keeps another name the plan does not remove (``hardlink_name``): it
  frees nothing. ``hard_link_names=True`` plans it anyway, freeing 0 bytes.

Space freed counts each file on disk once, however many of its names go.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from mediasift.actions.backends import BACKENDS, RemovalBackend, for_setting
from mediasift.actions.checks import KnownFile
from mediasift.core import paths
from mediasift.core.config import Settings
from mediasift.core.errors import MediaSiftError
from mediasift.core.types import Choice, FileRecord, FileStatus, MatchGroup, MatchKind, Root
from mediasift.db.connection import Database
from mediasift.db.files import FilesRepo
from mediasift.db.matches import Decision, MatchesRepo
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import JobContext
from mediasift.match.exact import ensure_full_hashes

BackendFactory = Callable[[str], RemovalBackend]

# Destinations in a plan are previews: the executor plans each one again right before moving.
PREVIEW_SESSION = "preview"

Identity = tuple[int, int] | tuple[str, int]


@dataclass(frozen=True, slots=True)
class PlanWarning:
    """Something the plan will not do, and why. ``code`` is short and stable."""

    code: str
    message: str
    group_id: int | None = None
    file_id: int | None = None


@dataclass(frozen=True, slots=True)
class PlanItem:
    """One file to remove, the files kept instead, and where it would go."""

    file: FileRecord
    full_hash: bytes
    keepers: tuple[KnownFile, ...]
    root: Root
    group_id: int
    backend: str
    destination: Path
    frees: int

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
    hashes = _hashes(db, candidates, job, settings)
    verified = _verified(candidates, hashes, kind, builder)
    freeing = _with_hard_links(verified, builder, hard_link_names)
    planned = _with_destinations(freeing, backend, builder)
    planned.sort(key=lambda item: (item.root.id, paths.path_to_bytes(item.file.rel_path)))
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
        chosen = list(matches.iter_groups(kind))
    else:
        chosen = []
        for group in (matches.get_group(group_id) for group_id in sorted(set(group_ids))):
            if group.kind is kind:
                chosen.append(group)
            else:
                builder.warn("wrong_kind", f"group {group.id} is not a {kind} group", group.id)
    decisions = matches.decisions_many(group.id for group in chosen)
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
    found: dict[int, _Candidate] = {}
    for group, decided in groups:
        keepers = {
            file_id: files[file_id]
            for file_id, decision in sorted(decided.items())
            if decision.choice is Choice.KEEP and _usable_keeper(files.get(file_id), roots)
        }
        removes = sorted(
            file_id
            for file_id, decision in decided.items()
            if decision.choice is Choice.REMOVE and file_id not in conflicts
        )
        if not removes:
            continue
        if not keepers:
            builder.refused.append(group.id)
            builder.warn(
                "no_keeper",
                f"group {group.id} keeps no present file of an enabled folder; nothing in it "
                "is removed",
                group.id,
            )
            continue
        for file_id in removes:
            candidate = _candidate(files.get(file_id), roots, group.id, file_id, builder)
            if candidate is not None:
                found.setdefault(file_id, candidate).keepers.update(keepers)
    return found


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


def _usable_keeper(record: FileRecord | None, roots: dict[int, Root]) -> bool:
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
            builder.warn(
                "keeper_unverifiable",
                f"no file kept instead of {shown} could be confirmed as a copy of it",
                candidate.group_id,
                file_id,
            )
            continue
        found.append(
            _Verified(candidate.record, candidate.root, candidate.group_id, digest, keepers)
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
            )
        )
    return found
