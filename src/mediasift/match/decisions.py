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
- in a group of similar pictures with camera raw files and developed ones (JPEG, HEIC and
  so on): the best of each is KEPT. The raw holds more, but the camera's or the user's own
  development cannot be made from it again, and most programs show only that one;
- every other available file: REMOVE ("duplicate of <keeper>"), except in bursts, where they
  stay UNDECIDED: a burst is a "pick the best" group and is never thinned out automatically;
- members that are missing or in a disabled folder are never keepers. Groups come from the
  library without them, so what was decided about them stays as it is, for when they are back.

Videos:

- **Whole-video copies** (``similar_video``): a member confirmed only by its sound
  (``evidence["by"] == "sound"``: a mirrored or filtered re-upload, or another video under the
  same song) stays UNDECIDED, "same sound, different picture: check before removing", and is
  never the keeper. The keeper is the best of the members whose picture was confirmed.
  A copy that has something the kept file lacks stays UNDECIDED too (:func:`_video_doubt`):
  a sound track, more than ``LONGER_SECONDS`` of video, or, without sound, a larger picture.
  The rules had to weigh one loss against another there, and that is the user's to do.
- **Clips** (``video_clip``): the long video, the group's centre (``evidence["centre"]``), is
  the keeper, whatever the engine ranks first; every clip stays UNDECIDED, "a part of <long>,
  0:12–0:27". A clip is never removed automatically: it may be the only copy someone shared,
  and the user decides. A clip group whose long video is unavailable, or ruled out by the user,
  gets no automatic decision.

Sound:

- **Copies of one recording** (``similar_audio``) and **copies of a voice note**
  (``voice_note``) are removed only when the kept file holds the sound and there is no doubt
  that it is the same. The evidence compares every member with the centre: ``coverage`` is the
  share of its sound that the centre has, ``centre_coverage`` the share of the centre's sound
  that it has, ``ber`` how much the two differ. Two strict limits:

  1. *Nothing is lost.* What goes must be in the centre, and the centre in what stays, each to
     ``WHOLE_SOUND``. Otherwise the file stays UNDECIDED, ``MORE_SOUND_REASON``. So that a
     trimmed copy never stands in for the full song, the keeper is chosen among the files with
     the most sound (:func:`_most_sound`), whatever the quality of the others.
  2. *A close call is the user's.* A member further than ``SURE_BER`` from the centre is
     UNDECIDED, ``CLOSE_CALL_REASON`` (it may be the song without its singer), and so is
     everything else when such a member is the one kept, which happens only when the user keeps
     it or nothing else is left.

  Evidence that is missing or damaged counts against removing.

  A lossless file is never removed for a lossy one either: it stays UNDECIDED,
  ``LOSSLESS_REASON``. The rules may have heard that it was made from a poor copy, or it
  may be trimmed, but if they are wrong the original is gone.
- **Tag hints** (``audio_tags``): tags say what somebody called a file, not what it sounds
  like. Every member stays UNDECIDED, there is no keeper, and nothing is ever suggested for
  removal. The user may decide about them, as in any group.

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
    RAW_EXTENSIONS,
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
FULL_SOUND_REASON = "kept: has sound the others lack"
COMPARED_REASON = "kept: the recording the others were compared with"
MORE_SOUND_REASON = "has sound the kept file lacks: check before removing"
MAYBE_MORE_SOUND_REASON = "may have sound the kept file lacks: check before removing"
CLOSE_CALL_REASON = "nearly the same sound: listen before deciding"
LOSSLESS_REASON = "lossless, which the kept file is not: check before removing"
LONGER_VIDEO_REASON = "longer than the kept file: check before removing"
LARGER_VIDEO_REASON = "a larger picture without sound: check before removing"
TAG_HINT_REASON = "same artist and title in the tags, sound not compared: listen before deciding"

WHOLE_SOUND = 0.97
"""The least share of a file's sound that must be in another for it to count as all of it."""
SURE_BER = 0.12
"""Highest bit error rate of a copy removed automatically. Copies measured at most 0.10 at
ordinary bit rates; only AAC at 48 kbit/s and less went higher (0.17), and is then left to the
user. A song with a voice twenty times quieter than the music measured 0.13 and more."""

FULL_SAMPLE_RATE = 32_000
"""Samples a second from which a lossless file can hold nearly all that people hear."""
LONGER_SECONDS = 1.0
"""Seconds that make a copy longer than the kept video. Converting can add up to half a second
of padding at the end."""
LARGER_SHARE = 1.05
"""How much wider and higher a picture must be to count as larger: not a few lines of padding."""

SOUND_KINDS = frozenset({MatchKind.SIMILAR_AUDIO, MatchKind.VOICE_NOTE})
"""The kinds of group whose members were compared by their sound."""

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
class SoundEvidence:
    """How a member's sound compares with the centre's (see ``match/sounds.py``).

    The defaults are the worst: a number the evidence lacks never speaks for removing.
    """

    ber: float = 1.0
    coverage: float = 0.0
    centre_coverage: float = 0.0

    @classmethod
    def of(cls, evidence: Mapping[str, object]) -> SoundEvidence:
        if evidence.get("centre") is True:
            return cls(0.0, 1.0, 1.0)
        ber = json_number(evidence.get("ber"))
        return cls(
            1.0 if ber is None else ber,
            json_number(evidence.get("coverage")) or 0.0,
            json_number(evidence.get("centre_coverage")) or 0.0,
        )

    @property
    def sure(self) -> bool:
        """Close enough to the centre to be the same recording without anybody listening."""
        return self.ber <= SURE_BER

    @property
    def in_centre(self) -> bool:
        """The centre has (nearly) all of this file's sound."""
        return self.coverage >= WHOLE_SOUND

    @property
    def has_centre(self) -> bool:
        """This file has (nearly) all of the centre's sound."""
        return self.centre_coverage >= WHOLE_SOUND

    @property
    def length(self) -> float:
        """Seconds of sound for each second the centre has: both shares are of the same stretch."""
        return self.centre_coverage / self.coverage if self.coverage > 0 else 0.0


@dataclass(frozen=True, slots=True)
class Roles:
    """What the evidence of a group says about its members.

    ``centre`` is the member marked as the centre (None when the matcher marks none, as the
    exact matcher does); ``sound_only`` the members of a whole-video group confirmed by their
    sound alone; ``ranges`` each clip's ``(start, end)`` in seconds of the long video;
    ``sounds`` how each member of a group of sound files compares with the centre.
    """

    centre: int | None = None
    sound_only: frozenset[int] = frozenset()
    ranges: Mapping[int, tuple[float, float]] = field(default_factory=dict)
    sounds: Mapping[int, SoundEvidence] = field(default_factory=dict)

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
        sounds = {
            member.file_id: SoundEvidence.of(member.evidence)
            for member in group.members
            if group.kind in SOUND_KINDS
        }
        return cls(centre, sound, ranges, sounds)

    def may_go(self, file_id: int) -> bool:
        """False for a member that stays undecided whichever file is kept."""
        if file_id in self.sound_only:
            return False
        sound = self.sounds.get(file_id)
        return sound is None or (sound.sure and sound.in_centre)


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
        for batch in batches(MatchesRepo(db).iter_groups(kind)):
            job.raise_if_cancelled()
            decisions = decide_batch(db, batch, roots, engine, summary)
            with db.transaction():
                _forget_outdated(db, decisions)
                summary.stored += MatchesRepo(db).set_decisions(decisions)
            stage.advance(len(batch))
    return summary


def _forget_outdated(db: Database, decisions: list[Decision]) -> None:
    """Forget the suggestions about members that are gone, where another file is kept now.

    They were made for the files kept then. Beside the new ones, a file that comes back could be
    marked for removal in favour of a file it was never weighed against.
    """
    matches = MatchesRepo(db)
    made: dict[int, dict[int, Decision]] = {}
    for decision in decisions:
        made.setdefault(decision.group_id, {})[decision.file_id] = decision
    earlier = matches.stored_decisions(made)
    now = matches.decisions_many(made)
    for group_id, before in earlier.items():
        after = {**now.get(group_id, {}), **made[group_id]}
        if _kept(before) == _kept(after):
            continue
        for file_id, decision in before.items():
            if decision.source is DecisionSource.AUTO and file_id not in after:
                matches.clear_decisions(group_id=group_id, file_id=file_id)


def _kept(decisions: Mapping[int, Decision]) -> set[int]:
    return {file_id for file_id, d in decisions.items() if d.choice is Choice.KEEP}


def batches(groups: Iterator[MatchGroup]) -> Iterator[list[MatchGroup]]:
    """Groups a page at a time: their files are looked up together."""
    while batch := list(islice(groups, _GROUPS_PER_BATCH)):
        yield batch


def decide_batch(
    db: Database,
    groups: list[MatchGroup],
    roots: Mapping[int, Root],
    engine: Chooser,
    summary: SuggestSummary,
) -> list[Decision]:
    """The automatic decisions for these groups, counted in ``summary``. Stores nothing."""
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
        found = decide_group(group, candidates, own, engine)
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


def is_available(candidate: Candidate) -> bool:
    """Present, and in a folder that is switched on: only such a file is kept or removed."""
    return candidate.record.status is FileStatus.PRESENT and candidate.root.enabled


def _eligible(available: list[Candidate], own: Mapping[int, Decision]) -> set[int]:
    """Files that may be the keeper: the ones the user keeps, else the ones not decided."""
    kept = {c.id for c in available if c.id in own and own[c.id].choice is Choice.KEEP}
    return kept or {c.id for c in available if c.id not in own}


def decide_group(
    group: MatchGroup,
    candidates: list[Candidate],
    own: Mapping[int, Decision],
    engine: Chooser,
) -> list[Decision] | None:
    """Decisions for every member, or None when no keeper can be suggested."""
    if group.kind is MatchKind.AUDIO_TAGS:
        # Before anything is ranked: no rule, folder or date may turn a hint into a removal.
        return [
            Decision(group.id, c.id, Choice.UNDECIDED, DecisionSource.AUTO, TAG_HINT_REASON)
            for c in candidates
        ]
    available = [c for c in candidates if is_available(c)]
    roles = Roles.of(group)
    eligible = _keeper_ids(group.kind, available, own, roles)
    if not eligible:
        return None
    # The reason compares the keeper with what would go: not with a member that stays undecided.
    removable = {c.id for c in available if not c.root.read_only and roles.may_go(c.id)}
    suggestion = engine.choose(available, eligible=eligible, against=removable)
    keeper = next(c for c in available if c.id == suggestion.keeper_id)
    keeper_name = _name(keeper)
    reason = suggestion.reason
    if group.kind is MatchKind.VIDEO_CLIP:
        reason = FULL_VIDEO_REASON
    elif group.kind in SOUND_KINDS and eligible == {keeper.id} and len(available) > 1:
        reason = _only_whole_reason(keeper.id, available, roles) or reason
    decisions = [Decision(group.id, keeper.id, Choice.KEEP, DecisionSource.AUTO, reason)]
    halves = _edited_halves(available, keeper.id)
    if group.kind is MatchKind.SIMILAR_IMAGE:
        halves |= _raw_and_developed(available, keeper, own, halves, engine)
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
    if kind in SOUND_KINDS:
        return _most_sound(_eligible(available, own), roles)
    return _eligible(available, own)


def _most_sound(eligible: set[int], roles: Roles) -> set[int]:
    """The files with (nearly) the most sound among those surely the same recording.

    Quality is judged among these only. The centre is any member, often a trimmed one, so
    what has all of its sound and more comes before it. When the user's choice, or a missing
    file, leaves nothing that is whole and sure, any file may stay: nothing is removed then.
    """
    sounds = {file_id: roles.sounds[file_id] for file_id in eligible if file_id in roles.sounds}
    whole = {i: sound.length for i, sound in sounds.items() if sound.sure and sound.has_centre}
    if not whole:
        return eligible
    longest = max(whole.values())
    return {file_id for file_id, length in whole.items() if length >= WHOLE_SOUND * longest}


def _only_whole_reason(keeper_id: int, available: list[Candidate], roles: Roles) -> str | None:
    """Why the one file that could be kept is kept, when its sound decided and not the rules."""
    kept = roles.sounds.get(keeper_id)
    if kept is None or not (kept.sure and kept.has_centre):
        return None
    others = [roles.sounds[c.id] for c in available if c.id != keeper_id and c.id in roles.sounds]
    sure = [other for other in others if other.sure]
    if sure and all(o.in_centre and o.length < WHOLE_SOUND * kept.length for o in sure):
        return FULL_SOUND_REASON
    return COMPARED_REASON if keeper_id == roles.centre else None


def _sound_doubt(kept: SoundEvidence, other: SoundEvidence) -> str | None:
    """Why ``other`` cannot go although ``kept`` stays, or None when it can."""
    if not other.in_centre:
        return MORE_SOUND_REASON
    if not (kept.sure and other.sure):
        return CLOSE_CALL_REASON
    if kept.has_centre:
        return None
    # What the centre has and the kept file lacks: this one has it too, or nobody knows.
    return MORE_SOUND_REASON if other.has_centre else MAYBE_MORE_SOUND_REASON


def _only_lossless(other: MediaMetadata | None, kept: MediaMetadata | None) -> bool:
    """``other`` is lossless at a full sample rate, and the kept file is not known to be."""
    if other is None or other.extra.get("lossless") is not True:
        return False
    rate = json_number(other.extra.get("sample_rate"))
    if rate is not None and rate < FULL_SAMPLE_RATE:
        return False  # a telephone recording, or a copy reduced to one
    return kept is None or kept.extra.get("lossless") is not True


def _video_doubt(kept: MediaMetadata | None, other: MediaMetadata | None) -> str | None:
    """What would be lost for good if ``other`` went, or None. Unknown facts raise no doubt."""
    if kept is None or other is None:
        return None
    kept_sound, other_sound = kept.extra.get("has_audio"), other.extra.get("has_audio")
    if other_sound is True and kept_sound is False:
        return MORE_SOUND_REASON
    if (other.duration_ms or 0) - (kept.duration_ms or math.inf) > LONGER_SECONDS * 1000:
        return LONGER_VIDEO_REASON
    if other_sound is False and kept_sound is True and _larger_picture(other, kept):
        return LARGER_VIDEO_REASON
    return None


def _larger_picture(one: MediaMetadata, other: MediaMetadata) -> bool:
    """Larger both across and down, so that black bars and turned copies do not count."""
    if not (one.width and one.height and other.width and other.height):
        return False
    return min(one.width / other.width, one.height / other.height) >= LARGER_SHARE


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


def _raw_and_developed(
    available: list[Candidate],
    keeper: Candidate,
    own: Mapping[int, Decision],
    halves: Mapping[int, str],
    engine: Chooser,
) -> dict[int, str]:
    """The best file of the sort the keeper is not (raw or developed), and why it is kept.

    Empty when there is none, when one is kept already, or when the user decided them all.
    """
    others = [c for c in available if _is_raw(c) is not _is_raw(keeper)]
    if any(_stays(c, own, halves) for c in others):
        return {}
    free = {c.id for c in others if c.id not in own}
    if not free:
        return {}
    best = engine.choose(available, eligible=free).keeper_id
    what = "the best developed picture beside" if _is_raw(keeper) else "the raw file beside"
    return {best: f"{what} {_name(keeper)}"}


def _is_raw(candidate: Candidate) -> bool:
    return candidate.record.path.suffix.lower() in RAW_EXTENSIONS


def _stays(candidate: Candidate, own: Mapping[int, Decision], halves: Mapping[int, str]) -> bool:
    """Whether this file is kept anyway: by the user, by its folder or by its edited pair."""
    if candidate.id in own:
        return own[candidate.id].choice is Choice.KEEP
    return candidate.root.read_only or candidate.id in halves


def _other(
    kind: MatchKind,
    candidate: Candidate,
    keeper: Candidate,
    keeper_name: str,
    halves: Mapping[int, str],
    roles: Roles,
) -> tuple[Choice, str]:
    """The decision about a file that is not the keeper."""
    if not is_available(candidate):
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
    if kind in SOUND_KINDS:
        unknown = SoundEvidence()
        doubt = _sound_doubt(
            roles.sounds.get(keeper.id, unknown), roles.sounds.get(candidate.id, unknown)
        )
        if doubt is not None:
            return Choice.UNDECIDED, doubt
    if kind is MatchKind.SIMILAR_AUDIO and _only_lossless(candidate.metadata, keeper.metadata):
        return Choice.UNDECIDED, LOSSLESS_REASON
    if kind is MatchKind.SIMILAR_VIDEO:
        lost = _video_doubt(keeper.metadata, candidate.metadata)
        if lost is not None:
            return Choice.UNDECIDED, lost
    return Choice.REMOVE, f"duplicate of {keeper_name}"
