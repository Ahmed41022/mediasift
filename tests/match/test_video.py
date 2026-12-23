"""The whole-video matcher on generated videos, and its parts on made-up signatures."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

import numpy as np
import pytest

from mediasift.core import ffmpeg
from mediasift.core.errors import JobCancelled
from mediasift.core.types import FileRecord, MatchGroup, MatchKind
from mediasift.db.connection import Database
from mediasift.db.matches import MatchesRepo
from mediasift.hashing.audio_fp import Fingerprint, compare, same_sound
from mediasift.hashing.video import VideoSignature
from mediasift.jobs.context import CancelToken, JobContext, Progress
from mediasift.match import video as video_module
from mediasift.match.exact import ExactMatcher
from mediasift.match.video import (
    AGREE_SHARE,
    PRESETS,
    SOUND_MAX_OFFSET,
    SOUND_ONLY_CONFIDENCE,
    STAGE_GROUPS,
    SimilarVideoMatcher,
    SimilarVideoResult,
    Thresholds,
    durations_agree,
    may_share_sound,
    picture_match,
    sharing_sounds,
)
from tests.match.library import Library
from tests.match.video_kit import DURATION, PICTURE_COPIES, copies, original, same_song
from tests.media.video import requires_ffmpeg, scene_video, trim

F = TypeVar("F", bound=Callable[..., None])


def needs_ffmpeg(test: F) -> F:
    marked: F = pytest.mark.ffmpeg(requires_ffmpeg(test))
    return marked


SEED = 1
UNRELATED = ("other3.mp4", "other4.mp4")
SONGS = ("song under 6.mp4", "song under 7.mp4")
DARK = ("dark1.mp4", "dark2.mp4")
COPY_NAMES = {
    "reencoded": "s1/reencoded.mp4",
    "half_size": "s1/half.mp4",
    "mkv": "s1/remuxed.mkv",
    "mov": "s1/remuxed.mov",
    "30fps": "s1/original30.mp4",
    "irregular_rate": "s1/irregular.mp4",
    "silent": "s1/silent.mp4",
}
WHOLE = frozenset({"s1/original.mp4", *COPY_NAMES.values(), "s1/mirrored.mp4"})
ROTATION = frozenset({"s1/rotated.mp4", "s1/turned.mp4"})


@dataclass
class Matched:
    """The module's library after one run: records by relative path, and the result."""

    lib: Library
    records: dict[str, FileRecord]
    result: SimilarVideoResult
    folder: Path

    def name(self, file_id: int) -> str:
        return next(rel for rel, record in self.records.items() if record.id == file_id)

    def groups(self) -> list[MatchGroup]:
        return list(MatchesRepo(self.lib.db).iter_groups(MatchKind.SIMILAR_VIDEO))

    def named(self) -> set[frozenset[str]]:
        return {frozenset(self.name(m.file_id) for m in g.members) for g in self.groups()}

    def group_with(self, rel: str) -> MatchGroup:
        file_id = self.records[rel].id
        return next(g for g in self.groups() if file_id in {m.file_id for m in g.members})


def _make_library_videos(folder: Path, work: Path) -> None:
    """The original of seed 1 and its copies, a song under two scenes, unrelated and dark
    videos, and a longer video with two clips of it; all made at once."""
    with ThreadPoolExecutor(8) as pool:
        src = pool.submit(original, folder, SEED)
        songs = pool.submit(same_song, work, folder, (6, 7))
        made = [
            pool.submit(scene_video, folder / name, seed, duration=DURATION, audio=True)
            for name, seed in zip(UNRELATED, (3, 4), strict=True)
        ]
        made += [
            pool.submit(scene_video, folder / name, seed, duration=DURATION, black_intro=10.0)
            for name, seed in zip(DARK, (9, 10), strict=True)
        ]
        long = scene_video(folder / "long.mp4", 8, duration=10.0, audio=True)
        made.append(pool.submit(trim, long, folder / "clip.mp4", 3.0, DURATION))
        made.append(pool.submit(trim, long, folder / "clip at start.mp4", 0.0, DURATION))
        made += list(copies(pool, folder, SEED, src.result()).values())
        for future in [*made, songs]:
            future.result()


@pytest.fixture(scope="module")
def matched(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Matched]:
    ffmpeg.configure()
    base = tmp_path_factory.mktemp("whole-videos")
    folder = base / "videos"
    _make_library_videos(folder, base / "work")
    db = Database.open(base / "library")
    lib = Library(db)
    records = lib.index(lib.add_root(folder))
    result = SimilarVideoMatcher(db, workers=2).run(JobContext())
    yield Matched(lib, records, result, folder)
    db.close()


# --------------------------------------------------------------------------- generated videos


@needs_ffmpeg
def test_the_groups_are_the_copies_and_nothing_else(matched: Matched) -> None:
    assert matched.named() == {WHOLE, ROTATION, frozenset(SONGS)}
    result = matched.result
    assert (result.videos, result.low_detail, result.groups) == (len(matched.records), 2, 3)
    assert result.by_sound > 0 and result.confirmed > result.by_sound


@needs_ffmpeg
@pytest.mark.parametrize("variant", PICTURE_COPIES)
def test_each_copy_is_confirmed_by_its_picture(matched: Matched, variant: str) -> None:
    group = matched.group_with("s1/original.mp4")
    names = [matched.name(m.file_id) for m in group.members]
    # Confirmed against the centre; when the copy is the centre, the original is. Stored
    # members come back by distance, so a copy at distance 0 may come before the centre.
    centre = next(m for m in group.members if m.evidence.get("centre"))
    centre_name = matched.name(centre.file_id)
    name = "s1/original.mp4" if centre_name == COPY_NAMES[variant] else COPY_NAMES[variant]
    member = group.members[names.index(name)]
    assert member.evidence["by"] == "picture", member.evidence
    assert member.evidence["agree"] >= AGREE_SHARE
    assert member.distance == pytest.approx(1 - member.evidence["agree"], abs=0.001)


@needs_ffmpeg
def test_rotation_by_metadata_groups_with_the_rotation_baked_in(matched: Matched) -> None:
    group = matched.group_with("s1/rotated.mp4")
    assert {matched.name(m.file_id) for m in group.members} == ROTATION
    assert group.members[1].evidence["by"] == "picture"
    # Turned by metadata it shows another picture than the original: the sound alone links
    # them, and the silent copies cannot be compared with it, so it stays out of that group.
    assert "s1/rotated.mp4" not in {
        matched.name(m.file_id) for m in matched.group_with("s1/original.mp4").members
    }


@needs_ffmpeg
def test_unrelated_videos_of_the_same_length_never_group(matched: Matched) -> None:
    grouped = set().union(*matched.named())
    assert not grouped & set(UNRELATED)
    first, second = (matched.records[name] for name in UNRELATED)
    assert first.signature.size != second.signature.size  # two different files


@needs_ffmpeg
def test_a_clip_of_a_longer_video_is_not_in_a_whole_video_group(matched: Matched) -> None:
    """Even the first four seconds of a ten-second video, whose samples all line up with
    the longer one's at offset 0: only the durations tell them apart. Clips are 6.4's."""
    grouped = set().union(*matched.named())
    assert not grouped & {"long.mp4", "clip.mp4", "clip at start.mp4"}


@needs_ffmpeg
def test_mostly_black_videos_are_left_out(matched: Matched) -> None:
    assert matched.result.low_detail == 2
    assert not set().union(*matched.named()) & set(DARK)


@needs_ffmpeg
def test_the_same_sound_under_a_mirrored_picture_joins_by_sound_only(matched: Matched) -> None:
    group = matched.group_with("s1/mirrored.mp4")
    assert {matched.name(m.file_id) for m in group.members} == WHOLE
    member = next(m for m in group.members if matched.name(m.file_id) == "s1/mirrored.mp4")
    assert member.evidence["by"] == "sound" and member.evidence["same_sound"] is True
    assert member.evidence["agree"] < AGREE_SHARE  # the picture was compared, and differs
    assert member.distance == max(m.distance for m in group.members)  # it comes last
    assert group.confidence <= SOUND_ONLY_CONFIDENCE


@needs_ffmpeg
def test_one_song_under_two_scenes_is_grouped_by_sound_only_the_known_risk_never_removed_alone(
    matched: Matched,
) -> None:
    """Two different videos with the same soundtrack and length look like copies to the
    sound. That is why a member confirmed by sound alone is marked ``"by": "sound"`` and the
    group's confidence stays low: suggestions must leave such members undecided, never
    remove them automatically."""
    group = matched.group_with(SONGS[0])
    assert {matched.name(m.file_id) for m in group.members} == set(SONGS)
    assert group.members[1].evidence["by"] == "sound"
    assert group.confidence <= SOUND_ONLY_CONFIDENCE


@needs_ffmpeg
def test_groups_carry_the_evidence_that_decided(matched: Matched) -> None:
    group = matched.group_with("s1/original.mp4")
    # Found by its mark: stored members come back by distance, and copies can be at 0 too.
    centre = next(m for m in group.members if m.evidence.get("centre"))
    members = [m for m in group.members if m is not centre]
    assert centre.evidence == {"centre": True} and centre.distance == 0.0
    sizes = [matched.records[matched.name(m.file_id)].signature.size for m in group.members]
    assert group.reclaimable_bytes == sum(sizes) - max(sizes)
    by_picture = [m for m in members if m.evidence["by"] == "picture"]
    for member in by_picture:
        evidence = member.evidence
        assert evidence["samples"] >= 7 and evidence["offset"] == 0.0, evidence
        assert evidence["phash"] <= 4 and evidence["dhash"] <= 4
    # The sound is recorded too where both have it.
    with_sound = [m for m in by_picture if "same_sound" in m.evidence]
    assert len(with_sound) >= 4
    assert all(m.evidence["same_sound"] and m.evidence["sound_ber"] < 0.3 for m in with_sound)
    picture_only = matched.group_with("s1/rotated.mp4")
    assert picture_only.confidence >= AGREE_SHARE


@needs_ffmpeg
def test_a_second_run_computes_no_features(matched: Matched) -> None:
    before = matched.named()
    again = SimilarVideoMatcher(matched.lib.db).run(JobContext())
    assert again.signatures.computed == 0 and again.fingerprints.computed == 0
    assert matched.named() == before


# --- small libraries ---


def _copy(matched: Matched, target: Path, names: dict[str, str]) -> None:
    """Copy kit files (by their name in the module's library) under new names."""
    for new, old in names.items():
        (target / new).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(matched.folder / old, target / new)


def _named(lib: Library, records: dict[str, FileRecord]) -> list[set[str]]:
    by_id = {record.id: rel for rel, record in records.items()}
    return [
        {by_id[m.file_id] for m in group.members}
        for group in MatchesRepo(lib.db).iter_groups(MatchKind.SIMILAR_VIDEO)
    ]


@needs_ffmpeg
def test_exact_copies_are_left_to_the_exact_matcher(
    matched: Matched, tmp_path: Path, lib: Library
) -> None:
    folder = tmp_path / "videos"
    _copy(
        matched,
        folder,
        {
            "a.mp4": "s1/original.mp4",
            "a copy.mp4": "s1/original.mp4",
            "a.mkv": "s1/remuxed.mkv",
            "b.mp4": UNRELATED[0],
            "b copy.mp4": UNRELATED[0],
        },
    )
    records = lib.index(lib.add_root(folder))
    ExactMatcher(lib.db).run(JobContext())

    # The copies meet through the re-muxed file; the lone pair of copies is not a group.
    SimilarVideoMatcher(lib.db).run(JobContext())
    assert _named(lib, records) == [{"a.mp4", "a copy.mp4", "a.mkv"}]

    SimilarVideoMatcher(lib.db, include_exact=True).run(JobContext())
    found = sorted(map(sorted, _named(lib, records)))
    assert found == [["a copy.mp4", "a.mkv", "a.mp4"], ["b copy.mp4", "b.mp4"]]


@needs_ffmpeg
def test_cancel_keeps_the_previous_groups_and_the_features(
    matched: Matched, tmp_path: Path, lib: Library
) -> None:
    folder = tmp_path / "videos"
    _copy(matched, folder, {"a.mp4": "s1/original.mp4", "a small.mp4": "s1/half.mp4"})
    root = lib.add_root(folder)
    records = lib.index(root)
    SimilarVideoMatcher(lib.db).run(JobContext())
    before = _named(lib, records)
    run = MatchesRepo(lib.db).latest_run(MatchKind.SIMILAR_VIDEO)
    assert before == [{"a.mp4", "a small.mp4"}]

    _copy(matched, folder, {"a.mkv": "s1/remuxed.mkv"})
    records = lib.index(root)
    token = CancelToken()

    def cancel_when_grouping(progress: Progress) -> None:
        if progress.stage == STAGE_GROUPS:
            token.cancel()

    with pytest.raises(JobCancelled):
        SimilarVideoMatcher(lib.db).run(JobContext(token, cancel_when_grouping))
    assert _named(lib, records) == before
    assert MatchesRepo(lib.db).latest_run(MatchKind.SIMILAR_VIDEO) == run

    again = SimilarVideoMatcher(lib.db).run(JobContext())
    assert (again.signatures.computed, again.fingerprints.computed) == (0, 0)
    assert _named(lib, records) == [{"a.mp4", "a small.mp4", "a.mkv"}]


# --------------------------------------------------------------------------- made-up signatures


def signature(
    hashes: np.ndarray, *, interval: float = 0.5, usable: np.ndarray | None = None
) -> VideoSignature:
    count = len(hashes)
    return VideoSignature(
        file_id=0,
        duration=count * interval,
        interval=interval,
        times=np.arange(count) * interval,
        phash=hashes.astype(np.uint64),
        dhash=(hashes ^ np.uint64(0xFFFF)).astype(np.uint64),
        usable=np.ones(count, np.bool_) if usable is None else usable,
    )


def random_hashes(seed: int, count: int) -> np.ndarray:
    return np.random.default_rng(seed).integers(0, 2**63, count, dtype=np.uint64)


def flip_bits(hashes: np.ndarray, bits: int) -> np.ndarray:
    return hashes ^ np.uint64((1 << bits) - 1)


def test_picture_match_lines_up_samples_by_time() -> None:
    hashes = random_hashes(1, 20)
    a = signature(hashes)
    same = picture_match(a, signature(flip_bits(hashes, 10)), 10)
    assert same is not None and (same.share, same.samples, same.offset) == (1.0, 20, 0.0)
    assert same.phash == 10 and same.dhash == 10
    # One bit more than the threshold on either hash: no sample agrees.
    beyond = picture_match(a, signature(flip_bits(hashes, 11)), 10)
    assert beyond is not None and beyond.share == 0.0

    # Started half a second later: found one sample on, at 19 of 20 samples.
    later = signature(np.concatenate([random_hashes(2, 1), hashes[:-1]]))
    found = picture_match(a, later, 10)
    assert found is not None and found.offset == 0.5 and found.samples == 19
    assert found.share == 1.0
    back = picture_match(later, a, 10)
    assert back is not None and back.offset == -0.5

    unrelated = picture_match(a, signature(random_hashes(3, 20)), 10)
    assert unrelated is not None and unrelated.share < 0.1


def test_picture_match_needs_enough_samples_compared() -> None:
    hashes = random_hashes(4, 10)
    a = signature(hashes)
    flat = np.zeros(10, np.bool_)
    flat[:3] = True  # only 3 of b's samples are usable: a's other 7 have no partner
    assert picture_match(a, signature(hashes, usable=flat), 10) is None
    flat[:5] = True
    assert picture_match(a, signature(hashes, usable=flat), 10) is not None
    single = signature(hashes[:1])
    assert picture_match(single, single, 10) is None  # one sample says too little


def test_picture_match_compares_from_the_video_sampled_less_often() -> None:
    hashes = random_hashes(5, 20)
    fine = signature(hashes)
    coarse = signature(hashes[::2], interval=1.0)
    for a, b in ((fine, coarse), (coarse, fine)):
        found = picture_match(a, b, 0)
        assert found is not None and (found.share, found.samples) == (1.0, 10)


def test_durations_agree_within_a_second_or_two_percent() -> None:
    assert durations_agree(10.0, 11.0) and not durations_agree(10.0, 11.01)
    assert durations_agree(100.0, 102.0) and not durations_agree(100.0, 102.1)
    assert durations_agree(0.5, 1.4)


def test_thresholds(db: Database) -> None:
    assert Thresholds.of("normal").bits == PRESETS["normal"] == 10
    assert Thresholds.of(12) == Thresholds(12, AGREE_SHARE)
    with pytest.raises(ValueError, match="preset"):
        Thresholds.of("tight")
    with pytest.raises(ValueError, match="between"):
        Thresholds.of(33)
    assert SimilarVideoMatcher(db, threshold="strict").thresholds.bits == 6


def made_up_sound(rng: np.random.Generator, count: int, quiet: float) -> Fingerprint:
    values = rng.integers(0, 2**32, count, dtype=np.uint32)
    return Fingerprint(values, rng.random(count) < quiet)


def copy_of(
    rng: np.random.Generator, sound: Fingerprint, ber: float, shift: int, cut: int
) -> Fingerprint:
    """``sound`` with ``ber`` of its bits flipped, starting ``shift`` hops later (silence in
    front) and ``cut`` hops shorter at the end."""
    flips = rng.random((len(sound), 32)) < ber
    noise = np.packbits(flips, axis=1).view(">u4").reshape(-1).astype(np.uint32)
    values = np.concatenate([np.zeros(shift, np.uint32), sound.values ^ noise])
    silent = np.concatenate([np.ones(shift, np.bool_), sound.silent])
    end = len(values) - cut
    return Fingerprint(values[:end], silent[:end])


def test_the_sound_prefilter_never_rules_out_a_pair_the_comparison_would_confirm() -> None:
    rng = np.random.default_rng(7)
    outcomes = set()
    for trial in range(120):
        sound = made_up_sound(rng, int(rng.integers(30, 400)), quiet=float(rng.uniform(0, 0.5)))
        if trial % 3 == 0:
            other = made_up_sound(rng, len(sound) + int(rng.integers(-20, 20)), 0.1)
        else:
            ber = float(rng.uniform(0.0, 0.4))
            other = copy_of(rng, sound, ber, int(rng.integers(0, 30)), int(rng.integers(0, 20)))
        for a, b in ((sound, other), (other, sound)):
            same = same_sound(compare(a, b, max_offset=SOUND_MAX_OFFSET))
            assert may_share_sound(a, b) or not same, trial
            outcomes.add((same, may_share_sound(a, b)))
    assert outcomes >= {(True, True), (False, False)}
    assert not may_share_sound(Fingerprint.empty(), made_up_sound(rng, 50, 0.0))


@pytest.mark.parametrize("length", [44, 130, 700])
def test_many_sounds_at_once_give_the_answers_of_one_pair_at_a_time(length: int) -> None:
    """All pairs that may share a sound are found, among lengths that vary, silence, sounds far
    longer or shorter than the rest, and copies close to the limit; and hardly any others."""
    rng = np.random.default_rng(length)
    sounds = [
        made_up_sound(rng, length + int(rng.integers(-20, 21)), float(rng.uniform(0, 0.4)))
        for _ in range(60)
    ]
    for _ in range(80):
        sound = sounds[int(rng.integers(60))]
        ber, shift = float(rng.uniform(0.2, 0.34)), int(rng.integers(0, 25))
        sounds.append(copy_of(rng, sound, ber, shift, int(rng.integers(0, 8))))
    sounds[5] = made_up_sound(rng, 9 * length, 0.0)
    sounds.append(copy_of(rng, sounds[5], 0.1, 3, 0))
    sounds.append(Fingerprint(sounds[7].values[:43], np.zeros(43, np.bool_)))
    order = rng.permutation(len(sounds))
    sounds = [sounds[int(n)] for n in order]
    firsts = 100
    stops = [min(len(sounds), row + 90) for row in range(firsts)]
    found = sharing_sounds(sounds, firsts, stops)
    wanted = {
        (a, b)
        for a in range(firsts)
        for b in range(a + 1, stops[a])
        if may_share_sound(sounds[a], sounds[b])
    }
    assert len(wanted) > 10
    assert found == sorted(set(found))
    assert wanted <= set(found)
    assert all(a < firsts and a < b < stops[a] for a, b in found)
    # A sound far longer than the others goes through with all of them.
    extra = [(a, b) for a, b in set(found) - wanted if len(sounds[a]) < 5 * length]
    assert len(extra) < 0.02 * len(wanted) + 5


def test_blocks_of_any_size_give_the_same_pairs(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = np.random.default_rng(3)
    sounds = [made_up_sound(rng, 90, 0.1) for _ in range(20)]
    sounds += [copy_of(rng, sound, 0.2, 2, 1) for sound in sounds]
    whole = sharing_sounds(sounds, 30, [40] * 30)
    assert len(whole) >= 18
    monkeypatch.setattr(video_module, "_ROWS", 7)
    monkeypatch.setattr(video_module, "_COLUMNS", 11)
    assert sharing_sounds(sounds, 30, [40] * 30) == whole
    assert sharing_sounds(sounds, 30, [40] * 30, threads=3) == whole
    monkeypatch.setattr(video_module, "_BLOCK_BYTES", 1)
    assert sharing_sounds(sounds, 30, [40] * 30) == whole
