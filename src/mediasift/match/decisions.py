"""Automatic decisions for stored groups: one keeper each, the rest to remove.

Choosing is left to a ``Chooser``, which is the keeper engine. It is passed in rather than
imported because the keeper package sits above this one: ``match`` must not import ``keeper``.
For the same reason ``Candidate``, the input of every keeper rule, is defined here.

What is written, per group:

- the keeper: KEEP, with the engine's reason;
- files that cannot be removed anyway (a read-only folder, or another name of the keeper's
  file): KEEP, saying why;
- both halves of an edited copy (``match.pairs``: ``IMG_E1234`` beside ``IMG_1234``,
  ``name-edited`` beside ``name``) when the group holds both: KEEP, "edited version of ..." and
  "original of ...". A suggestion never removes an original in favour of its own edited copy
  or the other way round; the user may still choose to;
- every other available file: REMOVE ("duplicate of <keeper>"), except in bursts, where they
  stay UNDECIDED: a burst is a "pick the best" group and is never thinned out automatically;
- members that are missing or in a disabled folder: UNDECIDED. They are never keepers.

Videos:

- **Whole-video copies** (``similar_video``): a member confirmed only by its sound
  (``evidence["by"] == "sound"``: a mirrored or filtered re-upload, or another video under the
  same song) stays UNDECIDED, "same sound, different picture: check before removing", and is
  never the keeper. The keeper is the best of the members whose picture was confirmed.
- **Clips** (``video_clip``): the long video, the group's centre (``evidence["centre"]``), is
  the keeper, whatever the engine ranks first; every clip stays UNDECIDED, "a part of <long>,
  0:12–0:27". A clip is never removed automatically: it may be the only copy someone shared,
  and the user decides. A clip group whose long video is unavailable, or ruled out by the user,
  gets no automatic decision.

Members are found by their evidence, never by their position: stored members come back
ordered by distance, and a member at distance 0 can come before the centre.

The user's decisions are never replaced (the repository enforces it) and steer the choice: a
file the user keeps is the keeper, and a file the user decided anything else about is never
picked. A group where every available file is ruled out that way gets no automatic decision.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import islice
from typing import Protocol

from mediasift.core import paths
from mediasift.core.types import (
    Choice,
    DecisionSource,
    FileRecord,
    FileStatus,
    MatchGroup,
    MatchKind,
    MediaMetadata,
    Root,
)
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo
from mediasift.db.files import FilesRepo
from mediasift.db.matches import Decision, MatchesRepo
from mediasift.db.metadata import MetadataRepo
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import JobContext
from mediasift.match.pairs import PairKind, find_pairs

STAGE = "choosing keepers"

SOUND_ONLY_REASON = "same sound, different picture: check before removing"
FULL_VIDEO_REASON = "the full video: the others are parts of it"

# Groups handled together: one lookup of files, metadata and features, one transaction.
_GROUPS_PER_BATCH = 200


def clock_text(seconds: float) -> str:
    """A time in a video as people read it: ``0:07``, ``12:30``, ``1:02:03``.

    Rounded to the nearest second; ranges are good to about half a second anyway.
    """
    whole = max(0, round(seconds))
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"


def range_text(start: float, end: float) -> str:
    """A part of a video, ``0:12–0:27``."""
    return f"{clock_text(start)}–{clock_text(end)}"


@dataclass(frozen=True, slots=True)
class Roles:
    """What the evidence of a group says about its members.

    ``centre`` is the member marked as the centre (None when the matcher marks none, as the
    exact matcher does); ``sound_only`` the members of a whole-video group confirmed by their
    sound alone; ``ranges`` each clip's ``(start, end)`` in seconds of the long video.
    """

    centre: int | None = None
    sound_only: frozenset[int] = frozenset()
    ranges: Mapping[int, tuple[float, float]] = field(default_factory=dict)

    @classmethod
    def of(cls, group: MatchGroup) -> Roles:
        centre = next((m.file_id for m in group.members if m.evidence.get("centre") is True), None)
        sound = frozenset(
            m.file_id
            for m in group.members
            if group.kind is MatchKind.SIMILAR_VIDEO and m.evidence.get("by") == "sound"
        )
        ranges: dict[int, tuple[float, float]] = {}
        if group.kind is MatchKind.VIDEO_CLIP:
            for member in group.members:
                found = clip_range(member.evidence)
                if found is not None and member.file_id != centre:
                    ranges[member.file_id] = found
        return cls(centre, sound, ranges)


def clip_range(evidence: Mapping[str, object]) -> tuple[float, float] | None:
    """A clip's ``(start, end)`` from its evidence, or None when it does not hold one."""
    start, end = json_number(evidence.get("start")), json_number(evidence.get("end"))
    if start is None or end is None:
        return None
    return start, end


def json_number(value: object) -> float | None:
    """A finite number stored as JSON, or None for anything else (text, bool, NaN)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


@dataclass(frozen=True, slots=True)
class Candidate:
    """A file of a group with everything a keeper rule may look at.

    ``features`` holds cached feature values by name, as stored (bytes); only the ones the
    chooser asked for are loaded.
    """

    record: FileRecord
    metadata: MediaMetadata | None
    root: Root
    features: Mapping[str, bytes] = field(default_factory=dict)

    @property
    def id(self) -> int:
        return self.record.id

    @property
    def identity(self) -> tuple[int, int]:
        """Equal only for names of one physical file. An unknown identity is its own."""
        sig = self.record.signature
        return (sig.dev, sig.inode) if sig.inode else (-1, self.record.id)


class Suggestion(Protocol):
    """What a chooser decided about one group."""

    @property
    def keeper_id(self) -> int: ...

    @property
    def reason(self) -> str:
        """Why the keeper was chosen, in plain words."""
        ...


class Chooser(Protocol):
    """Picks the file to keep. The keeper engine is one."""

    @property
    def features(self) -> Mapping[str, int]:
        """Cached features the rules read, by name, with their versions."""
        ...

    def choose(
        self,
        candidates: Sequence[Candidate],
        *,
        eligible: Collection[int] | None = None,
        against: Collection[int] | None = None,
    ) -> Suggestion:
        """Rank ``candidates``; the keeper is the best one whose id is in ``eligible``.

        The reason explains the keeper against the best of ``against`` when given: the files
        that would go, rather than another file that is kept anyway.
        """
        ...


@dataclass(slots=True)
class SuggestSummary:
    """Counts of a run of :func:`suggest_keepers`.

    ``skipped`` groups got no automatic decision: no file was available, or the user ruled
    out every one. ``stored`` counts rows written; the user's decisions are not among them.
    """

    groups: int = 0
    skipped: int = 0
    keep: int = 0
    remove: int = 0
    undecided: int = 0
    stored: int = 0


def suggest_keepers(
    db: Database, kind: MatchKind, job: JobContext, *, engine: Chooser
) -> SuggestSummary:
    """Write automatic decisions for every stored group of ``kind``.

    Groups stream from the library a page at a time, so memory stays flat. Running it again
    replaces the earlier automatic decisions and nothing else.
    """
    summary = SuggestSummary()
    roots = {root.id: root for root in RootsRepo(db).list()}
    total, _ = MatchesRepo(db).count_groups(kind)
    with job.stage(STAGE, total) as stage:
        for batch in _batches(MatchesRepo(db).iter_groups(kind)):
            job.raise_if_cancelled()
            decisions = _decide_batch(db, batch, roots, engine, summary)
            summary.stored += MatchesRepo(db).set_decisions(decisions)
            stage.advance(len(batch))
    return summary


def _batches(groups: Iterator[MatchGroup]) -> Iterator[list[MatchGroup]]:
    while batch := list(islice(groups, _GROUPS_PER_BATCH)):
        yield batch


def _decide_batch(
    db: Database,
    groups: list[MatchGroup],
    roots: Mapping[int, Root],
    engine: Chooser,
    summary: SuggestSummary,
) -> list[Decision]:
    ids = [member.file_id for group in groups for member in group.members]
    records = FilesRepo(db).get_many(ids)
    metadata = MetadataRepo(db).get_many(ids)
    features: dict[int, dict[str, bytes]] = {}
    for name, version in engine.features.items():
        for file_id, value in FeaturesRepo(db).get_many(ids, name, version).items():
            features.setdefault(file_id, {})[name] = value
    user = MatchesRepo(db).decisions_many(group.id for group in groups)
    decisions: list[Decision] = []
    for group in groups:
        summary.groups += 1
        candidates = [
            Candidate(record, metadata.get(file_id), root, features.get(file_id, {}))
            for file_id in (member.file_id for member in group.members)
            if (record := records.get(file_id)) is not None
            and (root := roots.get(record.root_id)) is not None
        ]
        own = {
            file_id: d
            for file_id, d in user.get(group.id, {}).items()
            if d.source is DecisionSource.USER
        }
        found = _decide_group(group, candidates, own, engine)
        if found is None:
            summary.skipped += 1
            continue
        for decision in found:
            if decision.file_id in own:
                continue
            decisions.append(decision)
            if decision.choice is Choice.KEEP:
                summary.keep += 1
            elif decision.choice is Choice.REMOVE:
                summary.remove += 1
            else:
                summary.undecided += 1
    return decisions


def _available(candidate: Candidate) -> bool:
    return candidate.record.status is FileStatus.PRESENT and candidate.root.enabled


def _eligible(available: list[Candidate], own: Mapping[int, Decision]) -> set[int]:
    """Files that may be the keeper: the ones the user keeps, else the ones not decided."""
    kept = {c.id for c in available if c.id in own and own[c.id].choice is Choice.KEEP}
    return kept or {c.id for c in available if c.id not in own}


def _decide_group(
    group: MatchGroup,
    candidates: list[Candidate],
    own: Mapping[int, Decision],
    engine: Chooser,
) -> list[Decision] | None:
    """Decisions for every member, or None when no keeper can be suggested."""
    available = [c for c in candidates if _available(c)]
    roles = Roles.of(group)
    eligible = _keeper_ids(group.kind, available, own, roles)
    if not eligible:
        return None
    # The reason compares the keeper with what would go: not with a sound-only member, which
    # stays undecided.
    removable = {c.id for c in available if not c.root.read_only and c.id not in roles.sound_only}
    suggestion = engine.choose(available, eligible=eligible, against=removable)
    keeper = next(c for c in available if c.id == suggestion.keeper_id)
    keeper_name = _name(keeper)
    reason = FULL_VIDEO_REASON if group.kind is MatchKind.VIDEO_CLIP else suggestion.reason
    decisions = [Decision(group.id, keeper.id, Choice.KEEP, DecisionSource.AUTO, reason)]
    halves = _edited_halves(available, keeper.id)
    for candidate in candidates:
        if candidate.id == keeper.id:
            continue
        choice, why = _other(group.kind, candidate, keeper, keeper_name, halves, roles)
        decisions.append(Decision(group.id, candidate.id, choice, DecisionSource.AUTO, why))
    return decisions


def _keeper_ids(
    kind: MatchKind, available: list[Candidate], own: Mapping[int, Decision], roles: Roles
) -> set[int]:
    """The files that may be suggested as the keeper.

    A clip group keeps its long video or nothing; a whole-video group never keeps a member
    confirmed by sound alone, even one the user keeps (that one stays kept, by the user).
    """
    if kind is MatchKind.VIDEO_CLIP:
        centre = roles.centre
        if centre is None or all(c.id != centre for c in available):
            return set()
        if centre in own and own[centre].choice is not Choice.KEEP:
            return set()
        return {centre}
    if kind is MatchKind.SIMILAR_VIDEO:
        return _eligible([c for c in available if c.id not in roles.sound_only], own)
    return _eligible(available, own)


def _name(candidate: Candidate) -> str:
    return paths.display_path(candidate.record.rel_path.name)


def _edited_halves(available: list[Candidate], keeper_id: int) -> dict[int, str]:
    """Why each file whose edited pair is whole in the group is kept.

    The other half named is the keeper when it is one, else the first pair found.
    """
    by_id = {candidate.id: candidate for candidate in available}
    reasons: dict[int, str] = {}
    for pair in find_pairs([candidate.record for candidate in available]):
        if pair.kind is not PairKind.EDITED:
            continue
        for own, other, what in (
            (pair.first, pair.second, "original of"),
            (pair.second, pair.first, "edited version of"),
        ):
            if own not in reasons or other == keeper_id:
                reasons[own] = f"{what} {_name(by_id[other])}"
    return reasons


def _other(
    kind: MatchKind,
    candidate: Candidate,
    keeper: Candidate,
    keeper_name: str,
    halves: Mapping[int, str],
    roles: Roles,
) -> tuple[Choice, str]:
    """The decision about a file that is not the keeper."""
    if not _available(candidate):
        what = "disabled" if not candidate.root.enabled else candidate.record.status.value
        return Choice.UNDECIDED, f"not available ({what})"
    if candidate.root.read_only:
        return Choice.KEEP, "in a read-only folder: it cannot be removed"
    if candidate.identity == keeper.identity:
        return Choice.KEEP, f"another name of {keeper_name} (hard link): removing it frees nothing"
    if candidate.id in halves:
        return Choice.KEEP, halves[candidate.id]
    if kind is MatchKind.BURST:
        return Choice.UNDECIDED, f"burst: {keeper_name} looks best, the rest is up to you"
    if kind is MatchKind.VIDEO_CLIP:
        span = roles.ranges.get(candidate.id)
        where = "" if span is None else f", {range_text(*span)}"
        return Choice.UNDECIDED, f"a part of {keeper_name}{where}"
    if candidate.id in roles.sound_only:
        return Choice.UNDECIDED, SOUND_ONLY_REASON
    return Choice.REMOVE, f"duplicate of {keeper_name}"
