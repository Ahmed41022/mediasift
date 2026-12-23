"""The sound of videos on made-up signatures: ruling pairs out many at a time changes nothing."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from mediasift.core.errors import JobCancelled
from mediasift.core.types import FileSignature, MatchGroup, MatchKind, MediaType
from mediasift.db.connection import Database
from mediasift.db.features import FeaturesRepo, FeatureValue
from mediasift.db.files import FilesRepo, FoundFile
from mediasift.db.matches import MatchesRepo
from mediasift.db.roots import RootsRepo
from mediasift.db.scans import ScansRepo
from mediasift.hashing.audio_fp import AUDIO_FP_VERSION, FEATURE_AFP, HOP_SECONDS, Fingerprint
from mediasift.hashing.video import FEATURE_FRAMES, VIDEO_VERSION, VideoSignature
from mediasift.jobs.context import CancelToken, JobContext
from mediasift.match import video as video_module
from mediasift.match.video import SimilarVideoMatcher, may_share_sound, sharing_sounds


def picture(rng: np.random.Generator, seconds: float) -> VideoSignature:
    count = int(seconds * 2)
    hashes = rng.integers(0, 2**64, (2, count), dtype=np.uint64)
    return VideoSignature(
        0, seconds, 0.5, np.arange(count) / 2, hashes[0], hashes[1], np.ones(count, np.bool_)
    )


def sound(rng: np.random.Generator, seconds: float) -> Fingerprint:
    count = round(seconds / HOP_SECONDS)
    return Fingerprint(rng.integers(0, 2**32, count, dtype=np.uint32), rng.random(count) < 0.1)


def changed(rng: np.random.Generator, original: Fingerprint, ber: float) -> Fingerprint:
    flips = np.packbits(rng.random((len(original), 32)) < ber, axis=1).view(">u4").reshape(-1)
    return Fingerprint(original.values ^ flips.astype(np.uint32), original.silent.copy())


def stored(db: Database, folder: Path, videos: list[tuple[VideoSignature, Fingerprint]]) -> None:
    folder.mkdir()
    root = RootsRepo(db).add(folder)
    found = [
        FoundFile(root.id, f"{n}.mp4", MediaType.VIDEO, FileSignature(1000 + n, n))
        for n in range(len(videos))
    ]
    FilesRepo(db).upsert_many(found, ScansRepo(db).start())
    FeaturesRepo(db).put_many(
        FeatureValue(n + 1, name, version, value, 1000 + n, n)
        for n, (frames, heard) in enumerate(videos)
        for name, version, value in (
            (FEATURE_FRAMES, VIDEO_VERSION, frames.to_bytes()),
            (FEATURE_AFP, AUDIO_FP_VERSION, heard.to_bytes()),
        )
    )


def groups(db: Database) -> list[tuple[object, ...]]:
    SimilarVideoMatcher(db, workers=2).run(JobContext())
    found: Sequence[MatchGroup] = list(MatchesRepo(db).iter_groups(MatchKind.SIMILAR_VIDEO))
    return [(group.members, group.confidence, group.reclaimable_bytes) for group in found]


def test_the_groups_are_those_of_comparing_every_pair(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = np.random.default_rng(12)
    videos = []
    for number in range(24):
        seconds = float(rng.choice([8.0, 8.4, 9.3, 15.0]))
        frames, heard = picture(rng, seconds), sound(rng, seconds)
        videos.append((frames, heard))
        videos.append((frames, changed(rng, heard, 0.1)))
        if number % 3 == 0:  # another picture under the same sound
            videos.append((picture(rng, seconds), changed(rng, heard, 0.15)))
        if number % 4 == 0:  # the same picture with another sound, or none
            videos.append((frames, sound(rng, seconds)))
            videos.append((frames, Fingerprint.empty()))
    videos = [videos[int(n)] for n in rng.permutation(len(videos))]
    stored(db, tmp_path / "videos", videos)
    quick = groups(db)

    def every_pair(
        sounds: Sequence[Fingerprint], firsts: int, stops: Sequence[int], *_: Any
    ) -> list[tuple[int, int]]:
        return [(a, b) for a in range(firsts) for b in range(a + 1, stops[a])]

    monkeypatch.setattr(video_module, "sharing_sounds", every_pair)
    assert quick == groups(db)
    evidence = [member.evidence for members, *_ in quick for member in members]  # type: ignore[attr-defined]
    assert {found.get("by") for found in evidence} == {None, "picture", "sound"}
    # A sound that differs is noted too where the picture says that it is a copy.
    assert False in {found.get("same_sound") for found in evidence}


def test_shifts_at_the_very_edge_are_judged_alone() -> None:
    """What lies past the end of one sound must not come round into the sum of another shift."""
    rng = np.random.default_rng(1)
    missed = 0
    for _ in range(60):
        one = Fingerprint(rng.integers(0, 2**32, 64, dtype=np.uint32), np.zeros(64, np.bool_))
        shift = int(rng.integers(17, 21))
        noisy = changed(rng, one, 0.285)
        more = rng.integers(0, 2**32, 60, dtype=np.uint32)
        other = Fingerprint(
            np.concatenate([noisy.values[shift:], more]), np.zeros(124 - shift, "?")
        )
        if may_share_sound(one, other):
            missed += (0, 1) not in sharing_sounds([one, other], 1, [2])
        if may_share_sound(other, one):
            missed += (0, 1) not in sharing_sounds([other, one], 1, [2])
    assert missed == 0


class CancelledIn:
    """Stands in for a function of the module: cancels in its call number ``at`` and counts the
    calls that begin after that."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, name: str, at: int, cancel: CancelToken):
        self._real, self._at, self._cancel = getattr(video_module, name), at, cancel
        self.calls = 0
        monkeypatch.setattr(video_module, name, self)

    def __call__(self, *args: Any, **more: Any) -> Any:
        self.calls += 1
        if self.calls == self._at:
            self._cancel.cancel()
        return self._real(*args, **more)

    @property
    def after(self) -> int:
        return self.calls - self._at


@pytest.mark.parametrize("threads", [1, 3])
def test_a_cancel_ends_the_comparing_of_sounds_at_the_next_block(
    monkeypatch: pytest.MonkeyPatch, threads: int
) -> None:
    """Counted in products of blocks, not in seconds: of some 400 of them only those that the
    threads were at are finished, and none of the blocks in the queue is begun."""
    rng = np.random.default_rng(5)
    sounds = [sound(rng, 8.0) for _ in range(400)]
    monkeypatch.setattr(video_module, "_ROWS", 20)
    monkeypatch.setattr(video_module, "_COLUMNS", 20)
    cancel = CancelToken()
    products = CancelledIn(monkeypatch, "_at_shifts", 151, cancel)
    with pytest.raises(JobCancelled):
        sharing_sounds(sounds, 200, [400] * 200, threads, cancel)
    # Two for each product: one for the bits, and one for where there is sound.
    assert 0 <= products.after < 2 * threads + 2


@pytest.mark.parametrize("step", ["_at_shifts", "compare"])
def test_a_cancelled_search_keeps_the_groups_of_the_last_one(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    rng = np.random.default_rng(6)
    same = sound(rng, 8.0)
    stored(db, tmp_path / "videos", [(picture(rng, 8.0), same) for _ in range(12)])
    before = groups(db)
    monkeypatch.setattr(video_module, "_ROWS", 2)
    monkeypatch.setattr(video_module, "_COLUMNS", 2)
    job = JobContext()
    counted = CancelledIn(monkeypatch, step, 1, job.cancel)
    with pytest.raises(JobCancelled):
        SimilarVideoMatcher(db, workers=1).run(job)
    assert counted.after < 2
    found = list(MatchesRepo(db).iter_groups(MatchKind.SIMILAR_VIDEO))
    assert [(g.members, g.confidence, g.reclaimable_bytes) for g in found] == before != []
