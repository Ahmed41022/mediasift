"""The clip finder on made-up signatures: voting, confirming, speed, loops, common pictures.

Each sample of a made-up video is a random pair of 64-bit hashes: neighbouring samples are
unrelated unless a test says otherwise, so where a clip lines up is never in doubt.
"""

from __future__ import annotations

import numpy as np
import pytest

from mediasift.core.errors import JobCancelled
from mediasift.db.connection import Database
from mediasift.hashing.video import VideoSignature
from mediasift.jobs.context import CancelToken, JobContext
from mediasift.match import clips as c
from mediasift.match.clips import (
    COMMON_VIDEOS,
    DEFAULT_THRESHOLD,
    MIN_CLIP_SECONDS,
    Clip,
    ClipMatcher,
    agreement,
    best_offset,
    drifts,
    merge_copies,
    resolve_chains,
    same_length,
)

INTERVAL = 0.5
U64 = np.uint64


def content(seed: int, count: int) -> np.ndarray:
    """Random hashes, shape (2, count): pHash row, dHash row."""
    rng = np.random.default_rng(seed)
    return rng.integers(0, np.iinfo(np.uint64).max, size=(2, count), dtype=np.uint64)


def noisy(hashes: np.ndarray, bits: int, seed: int) -> np.ndarray:
    """``hashes`` with ``bits`` different bits flipped in every value."""
    rng = np.random.default_rng(seed)
    out = hashes.copy()
    for index in np.ndindex(out.shape):
        flips = rng.choice(64, size=bits, replace=False)
        out[index] ^= U64(sum(1 << int(b) for b in flips))
    return out


def sig(file_id: int, hashes: np.ndarray, usable: np.ndarray | None = None) -> VideoSignature:
    count = hashes.shape[1]
    return VideoSignature(
        file_id=file_id,
        duration=count * INTERVAL,
        interval=INTERVAL,
        times=np.arange(count, dtype=np.float64) * INTERVAL,
        phash=hashes[0].copy(),
        dhash=hashes[1].copy(),
        usable=np.ones(count, np.bool_) if usable is None else usable,
    )


def find(
    db: Database, signatures: list[VideoSignature], min_clip_seconds: float = MIN_CLIP_SECONDS
) -> dict[int, Clip]:
    matcher = ClipMatcher(db, min_clip_seconds=min_clip_seconds)
    return matcher.find(signatures, JobContext()).clips


LONG = content(1, 40)  # 20 seconds


@pytest.mark.parametrize("start", [0, 10, 28])
def test_a_clip_is_found_at_its_offset(db: Database, start: int) -> None:
    long = sig(1, LONG)
    clip = sig(2, noisy(LONG[:, start : start + 12], 3, start))
    found = find(db, [long, clip])
    assert list(found) == [1]
    assert found[1].long == 0
    assert found[1].offset == start * INTERVAL
    assert found[1].agreed == 1.0
    assert found[1].compared == 12


def test_samples_beyond_the_threshold_do_not_agree(db: Database) -> None:
    long = sig(1, LONG)
    assert find(db, [long, sig(2, noisy(LONG[:, 10:22], DEFAULT_THRESHOLD + 2, 1))]) == {}
    assert list(find(db, [long, sig(2, noisy(LONG[:, 10:22], DEFAULT_THRESHOLD - 2, 1))])) == [1]


def test_both_hashes_must_agree(db: Database) -> None:
    part = LONG[:, 10:22].copy()
    part[1] = noisy(part[1:], DEFAULT_THRESHOLD + 4, 2)[0]  # same pHash, another dHash
    long, clip = sig(1, LONG), sig(2, part)
    assert agreement(clip, long, 5.0, DEFAULT_THRESHOLD).agreed == 0
    assert find(db, [long, clip]) == {}


def test_an_unrelated_video_is_not_a_clip(db: Database) -> None:
    assert find(db, [sig(1, LONG), sig(2, content(2, 12))]) == {}


def test_a_few_disagreeing_samples_are_allowed_but_not_many(db: Database) -> None:
    part = LONG[:, 10:30].copy()
    part[:, [3, 11]] = content(3, 2)  # 2 of 20 disagree: 90%
    assert list(find(db, [sig(1, LONG), sig(2, part)])) == [1]
    part[:, [6, 15, 18]] = content(4, 3)  # 5 of 20: 75%
    assert find(db, [sig(1, LONG), sig(2, part)]) == {}


def test_the_clip_must_agree_at_its_start_middle_and_end(db: Database) -> None:
    part = LONG[:, 10:30].copy()
    part[:, 16:20] = content(5, 4)  # 80% agree overall, but the last fifth not at all
    long, clip = sig(1, LONG), sig(2, part)
    found = agreement(clip, long, 5.0, DEFAULT_THRESHOLD)
    assert found.share == 0.8
    assert min(found.parts) < c.PART_SHARE
    assert not found.confirms()
    assert find(db, [long, clip]) == {}


def test_a_clip_running_past_the_end_of_the_longer_video_is_not_inside_it(db: Database) -> None:
    hangs = np.concatenate([LONG[:, 34:40], content(6, 6)], axis=1)
    long, clip = sig(1, LONG), sig(2, hangs)
    assert agreement(clip, long, 17.0, DEFAULT_THRESHOLD).share == 1.0  # the part inside
    assert find(db, [long, clip]) == {}


def test_videos_of_about_the_same_length_are_left_to_the_whole_video_matcher(
    db: Database,
) -> None:
    assert same_length(20.0, 19.0)
    assert same_length(100.0, 98.0)
    assert not same_length(100.0, 97.9)
    assert not same_length(20.0, 18.9)
    long = sig(1, LONG)
    assert find(db, [long, sig(2, LONG[:, 1:39])]) == {}  # 19 of 20 s
    assert list(find(db, [long, sig(2, LONG[:, 1:37])])) == [1]  # 18 of 20 s


def test_clips_shorter_than_the_minimum_are_not_reported(db: Database) -> None:
    long = sig(1, LONG)
    two_seconds = sig(2, LONG[:, 10:14])
    assert list(find(db, [long, two_seconds])) == [1]
    assert find(db, [long, two_seconds], min_clip_seconds=2.5) == {}
    # Fewer than MIN_SAMPLES usable samples is too little evidence, whatever the minimum.
    assert find(db, [long, sig(2, LONG[:, 10:13])], min_clip_seconds=1.0) == {}


def test_low_detail_samples_never_vote_or_agree(db: Database) -> None:
    flat = np.ones(40, np.bool_)
    flat[10:22] = False
    long = sig(1, LONG, usable=flat)
    clip = sig(2, LONG[:, 10:22])
    assert find(db, [long, clip]) == {}
    # A picture against a black frame is a disagreement, however alike their noise hashes.
    against_flat = agreement(clip, long, 5.0, DEFAULT_THRESHOLD)
    assert (against_flat.compared, against_flat.agreed) == (12, 0)
    # The clip's own low-detail samples are left out, the rest still place it.
    own = np.ones(12, np.bool_)
    own[:4] = False
    assert find(db, [sig(1, LONG), sig(2, LONG[:, 10:22], usable=own)])[1].offset == 5.0


def scenes(seed: int, count: int, length: int) -> np.ndarray:
    """Samples in scenes of ``length`` samples that look alike (2 bits apart), like footage."""
    looks = content(seed, -(-count // length))
    return noisy(np.repeat(looks, length, axis=1)[:, :count], 2, seed + 1)


@pytest.mark.parametrize(("speed", "count"), [(1.25, 16), (0.8, 12)])
def test_a_copy_at_another_speed_is_not_a_clip_even_when_it_mostly_agrees(
    db: Database, speed: float, count: int
) -> None:
    """Scenes of 2 s let a stretch played faster or slower agree at speed 1 in most samples."""
    footage = scenes(7, 80, 4)
    long = sig(1, footage)
    rows = np.rint(20 + speed * np.arange(count)).astype(int)
    other = sig(2, noisy(footage[:, rows], 2, 8))
    at_speed_one = max(
        (agreement(other, long, o, DEFAULT_THRESHOLD) for o in np.arange(5.0, 16.0, 0.5)),
        key=lambda a: a.share,
    )
    assert at_speed_one.confirms(), "the case must be one that speed 1 alone would accept"
    assert drifts(other, long, at_speed_one, DEFAULT_THRESHOLD)
    assert best_offset(other, long, [at_speed_one.offset], DEFAULT_THRESHOLD) is None
    assert find(db, [long, other]) == {}


def test_a_clip_at_speed_one_of_the_same_footage_is_found(db: Database) -> None:
    footage = scenes(7, 80, 4)
    long, clip = sig(1, footage), sig(2, noisy(footage[:, 21:33], 2, 9))
    found = find(db, [long, clip])
    assert found[1].offset == 10.5
    assert not drifts(clip, long, agreement(clip, long, 10.5, DEFAULT_THRESHOLD), 10)


def test_a_loop_gives_one_range_the_first_place_the_clip_fits(db: Database) -> None:
    base = content(9, 6)  # 3 s, repeated four times
    loop = np.concatenate([noisy(base, 2, n) for n in range(4)], axis=1)
    clip = loop[:, 8:16]  # starts 1 s into the second repetition
    found = find(db, [sig(1, loop), sig(2, clip)])
    assert list(found) == [1]
    assert found[1].offset == 1.0  # 1 s into the first repetition: the same picture


def test_common_pictures_do_not_vote(db: Database) -> None:
    logo = content(10, 2)
    others = []
    for n in range(COMMON_VIDEOS + 6):
        hashes = content(100 + n, 10)
        hashes[:, :2] = logo
        others.append(sig(100 + n, hashes))
    long_hashes = LONG.copy()
    long_hashes[:, :2] = logo
    long = sig(1, long_hashes)
    clip = sig(2, long_hashes[:, :12])
    found = ClipMatcher(db).find([long, clip, *others], JobContext())
    assert found.clips[1].long == 0 and found.clips[1].offset == 0.0
    # The logo samples of the clip and of every other video were dropped from the vote.
    assert found.common_samples == 2 * (len(others) + 1)
    assert set(found.clips) == {1}


def test_a_clip_that_is_only_common_pictures_is_not_placed(db: Database) -> None:
    logo = content(11, 6)
    signatures = []
    for n in range(COMMON_VIDEOS + 1):
        hashes = content(200 + n, 30)
        hashes[:, 10:16] = logo
        signatures.append(sig(200 + n, hashes))
    signatures.append(sig(2, logo))
    assert find(db, signatures) == {}


def test_a_clip_of_a_clip_goes_to_the_longest_container(db: Database) -> None:
    long = sig(1, LONG)
    middle = sig(2, LONG[:, 10:30])  # 10 s
    small = sig(3, LONG[:, 14:22])  # 4 s, inside both
    found = find(db, [long, middle, small])
    assert {k: (v.long, v.offset) for k, v in found.items()} == {1: (0, 5.0), 2: (0, 7.0)}


def test_chains_are_resolved_to_the_top_container(db: Database) -> None:
    """The small clip agrees with the middle one, and the middle one with the long one, but
    their differences add up: the small clip is too far from the long one to be found in it."""
    bits_a = U64(sum(1 << b for b in range(0, 6)))
    bits_b = U64(sum(1 << b for b in range(20, 26)))
    long = sig(1, LONG)
    middle = sig(2, LONG[:, 10:30] ^ bits_a)
    small = sig(3, LONG[:, 14:22] ^ bits_a ^ bits_b)
    found = find(db, [long, middle, small])
    assert {k: v.long for k, v in found.items()} == {1: 0, 2: 1}
    resolved = {clip.short: clip for clip in resolve_chains(found)}
    assert resolved[2].long == 0
    assert resolved[2].offset == pytest.approx(7.0)
    assert resolved[2].via == (1,)
    assert resolved[1].via == ()


def test_a_clip_goes_to_the_container_it_fits_best_not_a_longer_looser_one(
    db: Database,
) -> None:
    """A longer video holding the same pictures less closely (a copy played a little slower
    looks like this to a short clip) does not win for its length."""
    long = sig(1, LONG)
    looser = np.concatenate([content(12, 30), noisy(LONG[:, 10:22], 4, 13), content(14, 18)], 1)
    clip = sig(3, LONG[:, 10:22])
    found = find(db, [long, sig(2, looser), clip])
    assert (found[2].long, found[2].offset) == (0, 5.0)
    assert found[2].bits == 0.0


def test_clips_of_whole_copies_of_one_video_end_in_one_group() -> None:
    """Each clip fits the copy it was cut from best; both go to one copy."""
    copied = noisy(LONG, 3, 14)
    original, copy = sig(1, LONG), sig(2, copied)
    first, second = sig(3, LONG[:, 0:12]), sig(4, copied[:, 20:32])
    signatures = [original, copy, first, second]
    clips = [Clip(2, 0, 0.0, 1.0, 12, 0.0), Clip(3, 1, 10.0, 1.0, 12, 0.0)]
    merged = merge_copies(signatures, clips, DEFAULT_THRESHOLD)
    assert [(clip.long, clip.offset, clip.via) for clip in merged] == [
        (0, 0.0, ()),
        (0, 10.0, (1,)),
    ]
    # Different videos of the same length are not merged.
    other = sig(2, content(15, 40))
    assert merge_copies([original, other, first, second], clips, DEFAULT_THRESHOLD) == clips
    cancelled = CancelToken()
    cancelled.cancel()
    with pytest.raises(JobCancelled):
        merge_copies(signatures, clips, DEFAULT_THRESHOLD, cancelled)


@pytest.mark.parametrize("threshold", [-1, c.MAX_THRESHOLD + 1])
def test_thresholds_out_of_range_are_refused(db: Database, threshold: int) -> None:
    with pytest.raises(ValueError, match="threshold"):
        ClipMatcher(db, threshold=threshold)


@pytest.mark.parametrize("seconds", [0.0, -1.0, float("nan")])
def test_a_shortest_clip_must_be_positive(db: Database, seconds: float) -> None:
    with pytest.raises(ValueError, match="shortest clip"):
        ClipMatcher(db, min_clip_seconds=seconds)


def test_no_videos_find_nothing(db: Database) -> None:
    assert find(db, []) == {}
