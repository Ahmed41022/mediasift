"""What may be suggested for removal among sound files: stored evidence and metadata, no ffmpeg.

The two limits of ``match.decisions`` come first: a kept file must have all the sound of what
goes, and a close call is left to the user. Then tag hints, which never remove anything. The
groups are stored as the matchers store them, and the same likeness is stored with either file
as the centre, since which one it is depends on tiny differences.
"""

from __future__ import annotations

import itertools
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mediasift.actions.plan import build_plan
from mediasift.core.types import (
    Choice,
    DecisionSource,
    FileRecord,
    FileStatus,
    MatchGroup,
    MatchKind,
    MatchMember,
    MediaMetadata,
    Root,
)
from mediasift.db.connection import Database
from mediasift.db.matches import Decision, MatchesRepo
from mediasift.db.metadata import MetadataRepo, MetadataValue
from mediasift.db.roots import RootsRepo
from mediasift.jobs.context import JobContext
from mediasift.keeper import default_engine
from mediasift.match.decisions import (
    CLOSE_CALL_REASON,
    COMPARED_REASON,
    FULL_SOUND_REASON,
    LOSSLESS_REASON,
    MAYBE_MORE_SOUND_REASON,
    MORE_SOUND_REASON,
    TAG_HINT_REASON,
    suggest_keepers,
)
from tests.match.library import Library

AUDIO, VOICE, TAGS = MatchKind.SIMILAR_AUDIO, MatchKind.VOICE_NOTE, MatchKind.AUDIO_TAGS
KEEP, REMOVE, UNDECIDED = Choice.KEEP, Choice.REMOVE, Choice.UNDECIDED
CENTRE = {"centre": True}
KBIT = 1000


def like(ber: float = 0.1, coverage: float = 1.0, centre: float = 1.0) -> dict[str, Any]:
    """Evidence as ``match/sounds.py`` stores it for a member that is not the centre."""
    return {
        "ber": ber,
        "offset": 0.0,
        "compared": 180.0,
        "coverage": coverage,
        "centre_coverage": centre,
    }


def lossy(kbit: int = 128, codec: str = "mp3", **tags: Any) -> MediaMetadata:
    extra = {"lossless": False, "has_cover": False, "sample_rate": 44100, "channels": 2}
    return MediaMetadata(codec=codec, bitrate=kbit * KBIT, extra=extra, **tags)


def flac(rate: int = 44100) -> MediaMetadata:
    extra = {"lossless": True, "has_cover": False, "sample_rate": rate, "channels": 2}
    return MediaMetadata(codec="flac", bitrate=900 * KBIT, extra=extra)


class World:
    """Named sound files with metadata, one stored group of them, and what is suggested."""

    def __init__(self, lib: Library, folder: Path) -> None:
        self.lib = lib
        self.root: Root = lib.add_root(folder)
        self.records: dict[str, FileRecord] = {}
        self.group = 0
        self.kind = AUDIO

    def files(self, files: Mapping[str, MediaMetadata | None]) -> None:
        for number, name in enumerate(files):
            path = self.root.path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode() * (number + 2))
            os.utime(path, (1_600_000_000, 1_600_000_000))
        self.records = self.lib.index(self.root)
        MetadataRepo(self.lib.db).put_many(
            MetadataValue(r.id, "audio", 1, meta, r.signature.size, r.signature.mtime_ns)
            for name, meta in files.items()
            if meta is not None and (r := self.records[name])
        )

    def store(self, kind: MatchKind, members: Mapping[str, dict[str, Any]]) -> None:
        self.kind = kind
        stored = [
            MatchMember(self.records[name].id, float(number), evidence)
            for number, (name, evidence) in enumerate(members.items())
        ]
        group = MatchGroup(kind, tuple(stored))
        MatchesRepo(self.lib.db).replace_run(kind, [group], matcher="test", matcher_version=1)
        self.group = next(MatchesRepo(self.lib.db).iter_groups(kind)).id

    def decide(self, name: str, choice: Choice) -> None:
        user = Decision(self.group, self.records[name].id, choice, DecisionSource.USER, "mine")
        MatchesRepo(self.lib.db).set_decisions([user])

    def suggest(self) -> dict[str, tuple[Choice, str]]:
        suggest_keepers(self.lib.db, self.kind, JobContext(), engine=default_engine(self.kind))
        decided = MatchesRepo(self.lib.db).decisions(self.group)
        names = {record.id: name for name, record in self.records.items()}
        return {names[file_id]: (d.choice, d.reason) for file_id, d in decided.items()}

    def planned(self) -> set[str]:
        plan = build_plan(self.lib.db, kind=self.kind)
        return {item.file.rel_path.as_posix() for item in plan.items}


@pytest.fixture
def world(lib: Library, tmp_path: Path) -> World:
    return World(lib, tmp_path / "music")


def choices(found: Mapping[str, tuple[Choice, str]]) -> dict[str, Choice]:
    return {name: choice for name, (choice, _) in found.items()}


SOUND = pytest.mark.parametrize("kind", [AUDIO, VOICE])

# --------------------------------------------------------------------------- limit 1: all the sound


@SOUND
@pytest.mark.parametrize("centre", ["full.mp3", "trimmed.flac"])
def test_a_better_trimmed_copy_never_replaces_the_full_song(
    world: World, kind: MatchKind, centre: str
) -> None:
    world.files({"trimmed.flac": flac(), "full.mp3": lossy(64)})
    if centre == "full.mp3":
        members = {"full.mp3": CENTRE, "trimmed.flac": like(coverage=1.0, centre=0.85)}
    else:
        members = {"trimmed.flac": CENTRE, "full.mp3": like(coverage=0.85, centre=1.0)}
    world.store(kind, members)
    found = world.suggest()
    assert found["full.mp3"] == (KEEP, FULL_SOUND_REASON)
    if kind is VOICE:  # the song has all of its sound, so the limit lets it go
        assert found["trimmed.flac"] == (REMOVE, "duplicate of full.mp3")
        assert world.planned() == {"trimmed.flac"}
    else:  # but music that is lossless never goes for a lossy file
        assert found["trimmed.flac"] == (UNDECIDED, LOSSLESS_REASON)
        assert world.planned() == set()


@SOUND
def test_what_has_more_sound_than_the_kept_file_stays(world: World, kind: MatchKind) -> None:
    """One is cut at the start, the other at the end: neither holds the other."""
    world.files({"a.mp3": lossy(320), "b.mp3": lossy(64)})
    world.store(kind, {"a.mp3": CENTRE, "b.mp3": like(coverage=0.9, centre=0.9)})
    assert world.suggest() == {
        "a.mp3": world.suggest()["a.mp3"],
        "b.mp3": (UNDECIDED, MORE_SOUND_REASON),
    }
    assert world.suggest()["a.mp3"][0] is KEEP and world.planned() == set()


@SOUND
@pytest.mark.parametrize(("share", "choice"), [(0.97, REMOVE), (0.969, UNDECIDED)])
def test_the_limit_on_a_member_is_97_percent(
    world: World, kind: MatchKind, share: float, choice: Choice
) -> None:
    world.files({"centre.mp3": lossy(320), "other.mp3": lossy(64)})
    # Neither is longer: the rest of each does not agree.
    world.store(kind, {"centre.mp3": CENTRE, "other.mp3": like(coverage=share, centre=share)})
    assert choices(world.suggest()) == {"centre.mp3": KEEP, "other.mp3": choice}


@SOUND
@pytest.mark.parametrize(("share", "choice"), [(0.97, REMOVE), (0.969, UNDECIDED)])
def test_the_limit_on_a_kept_file_that_is_not_the_centre(
    world: World, kind: MatchKind, share: float, choice: Choice
) -> None:
    """The user keeps a member: the centre and the others go only when it has all of them."""
    world.files({"centre.mp3": lossy(64), "kept.mp3": lossy(320), "third.mp3": lossy(64)})
    members = {"centre.mp3": CENTRE, "kept.mp3": like(centre=share), "third.mp3": like()}
    world.store(kind, members)
    world.decide("kept.mp3", KEEP)
    found = world.suggest()
    assert choices(found) == {"centre.mp3": choice, "kept.mp3": KEEP, "third.mp3": choice}
    if choice is UNDECIDED:
        assert found["centre.mp3"][1] == MORE_SOUND_REASON
        assert world.planned() == set()


def test_what_a_short_kept_file_may_lack_is_said_with_a_maybe(world: World) -> None:
    world.files({"centre.mp3": lossy(), "short.mp3": lossy(), "other.mp3": lossy()})
    world.store(
        AUDIO,
        {"centre.mp3": CENTRE, "short.mp3": like(centre=0.8), "other.mp3": like(centre=0.8)},
    )
    world.decide("short.mp3", KEEP)
    found = world.suggest()
    assert found["other.mp3"] == (UNDECIDED, MAYBE_MORE_SOUND_REASON)
    assert found["centre.mp3"] == (UNDECIDED, MORE_SOUND_REASON)


def test_the_best_of_the_full_songs_is_kept_whichever_is_the_centre(world: World) -> None:
    world.files({"full low.mp3": lossy(64), "full high.mp3": lossy(256), "cut.flac": flac()})
    world.store(
        AUDIO,
        {
            "cut.flac": CENTRE,
            "full low.mp3": like(coverage=0.85),
            "full high.mp3": like(coverage=0.85),
        },
    )
    found = choices(world.suggest())
    # Against the short centre nobody can say that the two full songs end alike.
    assert found == {"full high.mp3": KEEP, "full low.mp3": UNDECIDED, "cut.flac": UNDECIDED}
    world.store(
        AUDIO,
        {"full low.mp3": CENTRE, "full high.mp3": like(), "cut.flac": like(centre=0.85)},
    )
    found = choices(world.suggest())
    assert found == {"full high.mp3": KEEP, "full low.mp3": REMOVE, "cut.flac": UNDECIDED}


def test_a_lossless_file_goes_only_for_another_lossless_one(world: World) -> None:
    files = {"kept.mp3": lossy(320), "real.flac": flac(), "phone.wav": flac(rate=16000)}
    world.files(files)
    world.store(AUDIO, {"kept.mp3": CENTRE, "real.flac": like(), "phone.wav": like()})
    world.decide("kept.mp3", KEEP)  # even when the user keeps the lossy one
    found = world.suggest()
    assert found["real.flac"] == (UNDECIDED, LOSSLESS_REASON)
    assert found["phone.wav"] == (REMOVE, "duplicate of kept.mp3")
    assert world.planned() == {"phone.wav"}


def test_of_two_lossless_files_one_may_go(world: World) -> None:
    world.files({"a.flac": flac(), "b.flac": flac(), "c.mp3": lossy(128)})
    world.store(AUDIO, {"a.flac": CENTRE, "b.flac": like(), "c.mp3": like()})
    assert sorted(choices(world.suggest()).values()) == [KEEP, REMOVE, REMOVE]


def test_a_lossless_file_stays_when_nothing_is_known_of_the_kept_one(world: World) -> None:
    world.files({"unread.mp3": None, "real.flac": flac()})
    world.store(AUDIO, {"unread.mp3": CENTRE, "real.flac": like()})
    world.decide("unread.mp3", KEEP)
    assert world.suggest()["real.flac"] == (UNDECIDED, LOSSLESS_REASON)


def test_noise_in_the_shares_does_not_make_a_poor_copy_the_longer_one(world: World) -> None:
    """Both shares a little low: an encoder's doing, not more sound."""
    world.files({"good.flac": flac(), "poor.mp3": lossy(32)})
    world.store(AUDIO, {"good.flac": CENTRE, "poor.mp3": like(0.17, 0.968, 0.972)})
    assert choices(world.suggest()) == {"good.flac": KEEP, "poor.mp3": UNDECIDED}


def test_a_read_only_short_copy_does_not_become_the_keeper(world: World) -> None:
    world.files({"full.mp3": lossy(64), "same.mp3": lossy(32)})
    archive = world.lib.add_root(world.root.path.parent / "archive")
    (archive.path / "short.flac").write_bytes(b"short")
    short = world.lib.index(archive)["short.flac"]
    world.records["short.flac"] = short
    world.lib.db.execute("UPDATE roots SET read_only = 1 WHERE id = ?", (archive.id,))
    assert RootsRepo(world.lib.db).get(archive.id).read_only
    world.store(AUDIO, {"full.mp3": CENTRE, "same.mp3": like(), "short.flac": like(centre=0.85)})
    found = choices(world.suggest())
    assert found == {"full.mp3": KEEP, "same.mp3": REMOVE, "short.flac": KEEP}
    assert world.planned() == {"same.mp3"}


# --------------------------------------------------------------------------- limit 2: close calls


@SOUND
@pytest.mark.parametrize(("ber", "choice"), [(0.12, REMOVE), (0.121, UNDECIDED), (0.21, UNDECIDED)])
def test_a_close_call_is_left_to_the_user(
    world: World, kind: MatchKind, ber: float, choice: Choice
) -> None:
    world.files({"a song.mp3": lossy(320), "quiet voice.mp3": lossy(64)})
    world.store(kind, {"a song.mp3": CENTRE, "quiet voice.mp3": like(ber)})
    found = world.suggest()
    assert choices(found) == {"a song.mp3": KEEP, "quiet voice.mp3": choice}
    if choice is UNDECIDED:
        assert found["quiet voice.mp3"][1] == CLOSE_CALL_REASON
        assert found["a song.mp3"][1] == COMPARED_REASON


@SOUND
def test_a_close_call_of_better_quality_is_not_the_keeper(world: World, kind: MatchKind) -> None:
    world.files({"song.mp3": lossy(128), "copy.mp3": lossy(64), "instrumental.flac": flac()})
    world.store(kind, {"song.mp3": CENTRE, "copy.mp3": like(), "instrumental.flac": like(ber=0.2)})
    found = world.suggest()
    assert found["instrumental.flac"] == (UNDECIDED, CLOSE_CALL_REASON)
    assert choices(found) == {
        "song.mp3": KEEP,
        "copy.mp3": REMOVE,
        "instrumental.flac": UNDECIDED,
    }


@SOUND
def test_nothing_goes_because_of_a_kept_close_call(world: World, kind: MatchKind) -> None:
    world.files({"song.mp3": lossy(128), "copy.mp3": lossy(64), "instrumental.flac": flac()})
    world.store(kind, {"song.mp3": CENTRE, "copy.mp3": like(), "instrumental.flac": like(ber=0.2)})
    world.decide("instrumental.flac", KEEP)
    found = world.suggest()
    assert found["song.mp3"] == found["copy.mp3"] == (UNDECIDED, CLOSE_CALL_REASON)
    assert world.planned() == set()


def test_without_the_centre_nothing_is_suggested_or_removed(world: World) -> None:
    world.files({"song.mp3": lossy(), "a.mp3": lossy(), "b.mp3": lossy()})
    world.store(AUDIO, {"song.mp3": CENTRE, "a.mp3": like(0.1), "b.mp3": like(0.09)})
    first = world.suggest()
    assert sorted(choices(first).values()) == [KEEP, REMOVE, REMOVE]
    world.lib.files.set_status([world.records["song.mp3"].id], FileStatus.MISSING)
    assert world.suggest() == {}  # the others were only compared with it
    assert world.planned() == set()
    world.lib.files.set_status([world.records["song.mp3"].id], FileStatus.PRESENT)
    assert world.suggest() == first


@SOUND
@pytest.mark.parametrize("lost", ["ber", "coverage", "centre_coverage"])
def test_evidence_that_is_missing_or_damaged_never_removes(
    world: World, kind: MatchKind, lost: str
) -> None:
    world.files({"centre.mp3": lossy(320), "other.mp3": lossy(64), "third.mp3": lossy(64)})
    for broken in ({}, {lost: None}, {lost: "1.0"}, {lost: True}):
        evidence = {**{k: v for k, v in like().items() if k != lost}, **broken}
        world.store(kind, {"centre.mp3": CENTRE, "other.mp3": evidence, "third.mp3": evidence})
        world.decide("other.mp3", KEEP)
        found = choices(world.suggest())
        assert found["third.mp3"] is UNDECIDED
        # Whether the kept file is in the centre says nothing about losing the centre.
        assert lost == "coverage" or found["centre.mp3"] is UNDECIDED


SHARES = st.sampled_from([0.5, 0.8, 0.9, 0.95, 0.969, 0.97, 0.99, 1.0])
BERS = st.sampled_from([0.0, 0.1, 0.12, 0.121, 0.16, 0.21, 0.3])
QUALITY = st.sampled_from([lossy(32), lossy(320), lossy(96, "opus"), flac(), None])
PEOPLE = st.sampled_from([None, None, None, KEEP, REMOVE, UNDECIDED])


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    kind=st.sampled_from([AUDIO, VOICE, TAGS]),
    members=st.lists(st.tuples(BERS, SHARES, SHARES, QUALITY, PEOPLE), min_size=1, max_size=4),
    centre=st.tuples(QUALITY, PEOPLE),
)
def test_no_automatic_removal_breaks_a_limit(
    tmp_path_factory: pytest.TempPathFactory,
    kind: MatchKind,
    members: Sequence[tuple[float, float, float, MediaMetadata | None, Choice | None]],
    centre: tuple[MediaMetadata | None, Choice | None],
) -> None:
    """The limits as written in the plan, checked on whatever is suggested."""
    folder = tmp_path_factory.mktemp("limits")
    names = ["centre.mp3", *(f"{n}.mp3" for n in range(len(members)))]
    evidence = {name: like(*m[:3]) for name, m in zip(names[1:], members, strict=True)}
    with Database.open(folder / "library") as db:
        world = World(Library(db), folder / "music")
        world.files(dict(zip(names, [centre[0], *(m[3] for m in members)], strict=True)))
        world.store(kind, {"centre.mp3": CENTRE, **evidence})
        user = dict(zip(names, [centre[1], *(m[4] for m in members)], strict=True))
        for name, choice in user.items():
            if choice is not None:
                world.decide(name, choice)
        world.suggest()
        decided = MatchesRepo(db).decisions(world.group)
        names_of = {record.id: name for name, record in world.records.items()}
        automatic = {
            names_of[i]: d.choice for i, d in decided.items() if d.source is DecisionSource.AUTO
        }
        gone = {name for name, choice in automatic.items() if choice is REMOVE}
        if kind is TAGS:
            assert set(automatic.values()) <= {UNDECIDED}
            return
        kept = [names_of[i] for i, d in decided.items() if d.choice is KEEP]
        # Several files are kept only by the user; then at least one must allow each removal.
        for name in gone:
            assert any(_allowed(evidence.get(k), evidence.get(name)) for k in kept), (kept, name)


def _allowed(kept: Mapping[str, float] | None, gone: Mapping[str, float] | None) -> bool:
    """The rule of the task in its own words; None is the centre."""
    if gone is not None and (gone["coverage"] < 0.97 or gone["ber"] > 0.12):
        return False
    return kept is None or (kept["centre_coverage"] >= 0.97 and kept["ber"] <= 0.12)


# --------------------------------------------------------------------------- tag hints

SAME = {"artist": "فيروز", "title": "زهرة المدائن"}


def test_tag_hints_are_all_left_to_the_user(world: World) -> None:
    """Whatever the rules would say: a folder of copies, a copy's name, another quality."""
    world.files(
        {
            "Music/song.flac": flac(),
            "Downloads/song (1).mp3": lossy(32),
            "WhatsApp Audio/song copy.mp3": lossy(8),
        }
    )
    world.store(TAGS, {name: {**SAME, "duration": 200.0} for name in world.records})
    found = world.suggest()
    assert found == dict.fromkeys(world.records, (UNDECIDED, TAG_HINT_REASON))
    assert world.planned() == set()


def test_deciding_about_one_tag_hint_suggests_nothing_about_the_others(world: World) -> None:
    world.files({"a.mp3": lossy(), "b.mp3": lossy(), "c.mp3": lossy()})
    world.store(TAGS, {"a.mp3": CENTRE | SAME, "b.mp3": SAME, "c.mp3": SAME})
    world.decide("a.mp3", KEEP)
    assert choices(world.suggest()) == {"a.mp3": KEEP, "b.mp3": UNDECIDED, "c.mp3": UNDECIDED}
    assert world.planned() == set()
    world.decide("b.mp3", REMOVE)
    assert choices(world.suggest())["c.mp3"] is UNDECIDED
    assert world.planned() == {"b.mp3"}


def test_no_automatic_removal_of_a_tag_hint_can_be_in_the_library(world: World) -> None:
    """Every way a member can look, and the counts say it is all undecided."""
    qualities = [flac(), lossy(320), lossy(32), None]
    world.files({f"{n}.mp3": meta for n, meta in enumerate(qualities)})
    for centre, twin in itertools.permutations(world.records, 2):
        members = {name: like() | SAME for name in world.records}
        world.store(TAGS, members | {centre: CENTRE | SAME, twin: like(ber=0.0) | SAME})
        summary = suggest_keepers(world.lib.db, TAGS, JobContext(), engine=default_engine(TAGS))
        assert (summary.keep, summary.remove, summary.undecided) == (0, 0, 4)
        stored = world.lib.db.execute(
            "SELECT count(*) FROM decisions d JOIN match_groups g ON g.id = d.group_id"
            " WHERE g.kind = 'audio_tags' AND d.source = 'auto' AND d.choice <> 'undecided'"
        ).fetchone()
        assert stored == (0,)
        assert build_plan(world.lib.db, kind=TAGS).items == ()


# --------------------------------------------------------------------------- the choice explained


def test_the_reason_compares_with_what_would_go(world: World) -> None:
    world.files({"a.mp3": lossy(128), "b.mp3": lossy(320), "c.flac": flac()})
    world.store(AUDIO, {"a.mp3": CENTRE, "b.mp3": like(), "c.flac": like(ber=0.2)})
    assert world.suggest()["b.mp3"] == (
        KEEP,
        "kept: better sound quality (MP3, 320 kbit/s)",
    )


def test_voice_notes_keep_the_original_name_not_the_larger_file(world: World) -> None:
    world.files({"PTT-20240102-WA0001.opus": lossy(16, "opus"), "sara.wav": flac()})
    world.store(VOICE, {"sara.wav": CENTRE, "PTT-20240102-WA0001.opus": like()})
    found = world.suggest()
    assert found["PTT-20240102-WA0001.opus"] == (KEEP, "kept: name or format of a voice recorder")
    assert found["sara.wav"][0] is REMOVE
