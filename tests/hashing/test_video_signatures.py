"""Video signatures: sampling by time, stability under copies, separation, storage, helpers."""

from __future__ import annotations

import dataclasses
import struct
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from itertools import combinations
from pathlib import Path
from typing import TypeVar

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mediasift.core import ffmpeg
from mediasift.core.errors import ReaderError
from mediasift.hashing import video as v
from mediasift.hashing.video import (
    MAX_SAMPLES,
    MISSING,
    SAMPLE_INTERVAL,
    VideoSignature,
    aligned_distances,
    frame_index,
    nearest_samples,
    sample_interval,
    video_signature,
)
from mediasift.match.index import HashIndex
from tests.media.video import (
    SOURCES,
    audio_only,
    frame_rate,
    irregular_frame_rate,
    make_video,
    reencode,
    requires_ffmpeg,
    rotated,
    scaled,
    scene_video,
    to_container,
    transposed,
)

F = TypeVar("F", bound=Callable[..., None])


def needs_ffmpeg(test: F) -> F:
    marked: F = pytest.mark.ffmpeg(requires_ffmpeg(test))
    return marked


COPY_BITS = 8
"""Most bits any usable sample of a copy may differ by, on pHash and on dHash (measured: 4 with
ffmpeg 7.1 on Windows, 5 with 6.1 on Linux)."""
UNRELATED_BITS = 14
"""Fewest bits any sample of unrelated videos may differ by (measured: 21 on dHash, 24 on
pHash); per pair of videos the median must be at least ``UNRELATED_MEDIAN``."""
UNRELATED_MEDIAN = 24

COPIES = ("reencoded", "half_size", "mkv", "mov", "irregular_rate", "black_intro")
UNRELATED_SEEDS = (2, 3, 4, 5)


@pytest.fixture(autouse=True)
def _tools_on_path() -> Iterator[None]:
    ffmpeg.configure()
    yield
    ffmpeg.configure()


@dataclass
class Measured:
    """Signatures of the generated videos, by name, and the distance table built from them."""

    signatures: dict[str, VideoSignature]
    files: dict[str, Path]
    rows: dict[str, list[tuple[np.ndarray, int]]] = field(default_factory=dict)

    def add(self, row: str, a: str, b: str) -> np.ndarray:
        distances = aligned_distances(self.signatures[a], self.signatures[b])
        self.rows.setdefault(row, []).append((distances, int((distances[0] == MISSING).sum())))
        return distances

    def table(self) -> str:
        """Per kind of pair: samples compared, missing, and min / median / p95 / max bits."""
        lines = [f"{'pair':16}{'n':>5}{'miss':>5}   pHash min med p95 max   dHash min med p95 max"]
        for name, entries in self.rows.items():
            found = np.concatenate([d[:, d[0] != MISSING] for d, _ in entries], axis=1)
            missing = sum(m for _, m in entries)
            cells = ""
            for bits in found:
                cells += f"   {bits.min():9d} {np.median(bits):3.0f} {np.percentile(bits, 95):3.0f}"
                cells += f" {bits.max():3d}"
            lines.append(f"{name:16}{found.shape[1]:5d}{missing:5d}{cells}")
        return "\n".join(lines)


def _parallel(jobs: dict[str, Callable[[], Path]]) -> dict[str, Path]:
    """Run ffmpeg jobs at once: each is a separate process, so threads are enough."""
    with ThreadPoolExecutor(6) as pool:
        futures = {name: pool.submit(job) for name, job in jobs.items()}
        return {name: future.result() for name, future in futures.items()}


@pytest.fixture(scope="module")
def measured(tmp_path_factory: pytest.TempPathFactory) -> Measured:
    folder = tmp_path_factory.mktemp("video-signatures")
    sources: dict[str, Callable[[], Path]] = {
        "src": lambda: scene_video(folder / "src.mp4", 1, audio=True),
        "src30": lambda: scene_video(folder / "src30.mp4", 1, fps=30),
        "black_intro": lambda: scene_video(folder / "intro.mp4", 1, black_intro=1.0, fade=0.5),
    }
    for seed in UNRELATED_SEEDS:
        sources[f"seed{seed}"] = partial(scene_video, folder / f"seed{seed}.mp4", seed)
    for name in SOURCES:
        sources[name] = partial(make_video, folder / f"{name}.mp4", name, duration=3, audio=False)
    files = _parallel(sources)
    src, src30 = files["src"], files["src30"]
    files |= _parallel(
        {
            "rate15": lambda: frame_rate(src30, folder / "rate15.mp4", 15),
            "reencoded": lambda: reencode(src, folder / "reencoded.mp4", crf=32),
            "half_size": lambda: scaled(src, folder / "half.mp4", 80),
            "mkv": lambda: to_container(src, folder / "remuxed.mkv"),
            "mov": lambda: to_container(src, folder / "remuxed.mov"),
            "irregular_rate": lambda: irregular_frame_rate(src, folder / "irregular.mp4"),
            "rotated": lambda: rotated(src, folder / "rotated.mp4", 90),
            "turned": lambda: transposed(src, folder / "turned.mp4", "cclock"),
        }
    )
    with ThreadPoolExecutor(6) as pool:
        computed = dict(zip(files, pool.map(video_signature, files.values()), strict=True))
    result = Measured(computed, files)
    for name in COPIES:
        result.add(name, "src", name)
    result.add("30->15 fps", "src30", "rate15")
    result.add("15 vs 30 fps", "src", "src30")
    result.add("rotation baked", "rotated", "turned")
    result.add("rotated only", "src", "rotated")
    for a, b in combinations(["src", *(f"seed{s}" for s in UNRELATED_SEEDS)], 2):
        result.add("UNRELATED seeds", a, b)
    for a, b in combinations(SOURCES, 2):
        result.add("UNRELATED lavfi", a, b)
    return result


# --------------------------------------------------------------------------- sampling


@needs_ffmpeg
def test_print_distance_table(measured: Measured) -> None:
    """The table the whole-video matcher and the clip finder pick thresholds from (-s)."""
    print("\n" + measured.table())
    assert "UNRELATED lavfi" in measured.rows


@needs_ffmpeg
def test_samples_are_taken_every_half_second(measured: Measured) -> None:
    src = measured.signatures["src"]
    assert src.interval == SAMPLE_INTERVAL
    assert src.times.tolist() == [n * 0.5 for n in range(12)]
    assert src.duration == pytest.approx(6.0, abs=0.1)
    assert src.usable.all()
    # Another frame rate of the same content: the same moments.
    assert measured.signatures["src30"].times.tolist() == src.times.tolist()


@needs_ffmpeg
@pytest.mark.parametrize("copy", [*COPIES, "30->15 fps", "15 vs 30 fps", "rotation baked"])
def test_copies_have_the_same_signature(measured: Measured, copy: str) -> None:
    (distances, missing), *_ = measured.rows[copy]
    expected_missing = 2 if copy == "black_intro" else 0  # its first second is black
    assert missing == expected_missing, measured.table()
    found = distances[:, distances[0] != MISSING]
    assert found.max() <= COPY_BITS, f"{copy}\n{measured.table()}"


@needs_ffmpeg
def test_a_copy_rotated_by_metadata_only_relative_to_the_original_is_not_expected_to_match(
    measured: Measured,
) -> None:
    """It shows another picture: turned a quarter. Its baked twin matches it instead."""
    (distances, _), *_ = measured.rows["rotated only"]
    assert np.median(distances) >= UNRELATED_MEDIAN, measured.table()


@needs_ffmpeg
@pytest.mark.parametrize("row", ["UNRELATED seeds", "UNRELATED lavfi"])
def test_unrelated_videos_are_clearly_different(measured: Measured, row: str) -> None:
    for distances, missing in measured.rows[row]:
        assert missing == 0
        assert distances.min() >= UNRELATED_BITS, measured.table()
        assert np.median(distances) >= UNRELATED_MEDIAN, measured.table()
    worst_copy = max(
        int(d[:, d[0] != MISSING].max()) for name in COPIES for d, _ in measured.rows[name]
    )
    best_unrelated = min(int(d.min()) for d, _ in measured.rows[row])
    assert worst_copy < best_unrelated


@needs_ffmpeg
def test_black_frames_and_fades_from_black_are_low_detail(measured: Measured) -> None:
    intro = measured.signatures["black_intro"]
    # Black until 1 s, then a half-second fade. A sample shows the last frame before a
    # quarter second later, so 0.0 and 0.5 are black and 1.0 is part-way through the fade.
    assert intro.usable.tolist() == [False, False] + [True] * 10
    assert intro.low_detail_share == pytest.approx(2 / 12)


@needs_ffmpeg
def test_a_flat_video_is_all_low_detail(tmp_path: Path) -> None:
    flat = scene_video(tmp_path / "flat.mp4", 1, duration=2.0, black_intro=5.0)
    signature = video_signature(flat)
    assert len(signature) == 4 and not signature.usable.any()
    assert aligned_distances(signature, signature).shape == (2, 0)


def test_the_sampling_rule() -> None:
    assert sample_interval(None) == SAMPLE_INTERVAL
    assert sample_interval(float("nan")) == SAMPLE_INTERVAL
    assert sample_interval(0.0) == SAMPLE_INTERVAL
    assert sample_interval(6.0) == 0.5
    assert sample_interval(3600.0) == 0.5  # 7200 samples
    assert sample_interval(3600.5) == 1.0
    assert sample_interval(4 * 3600.0) == 2.0
    assert sample_interval(10 * 3600.0) == 5.0
    for hours in (0.5, 1, 1.01, 2.7, 4, 9.99, 24):
        duration = hours * 3600
        assert duration / sample_interval(duration) <= MAX_SAMPLES
        assert sample_interval(duration) % SAMPLE_INTERVAL == 0


@needs_ffmpeg
def test_sample_counts_of_short_and_very_long_videos(
    measured: Measured, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    short = scene_video(tmp_path / "short.mp4", 7, duration=0.4)
    assert video_signature(short).times.tolist() == [0.0]

    # A four-hour recording, as far as the probe can tell: one sample every 2 s.
    src = measured.files["src"]
    real_probe = ffmpeg.probe
    hours = 4 * 3600.0

    def long_probe(path: Path, **kwargs: object) -> ffmpeg.Probe:
        info = real_probe(path, **kwargs)  # type: ignore[arg-type]
        assert info.video is not None
        stream = dataclasses.replace(info.video, duration=hours)
        return dataclasses.replace(info, duration=hours, video=stream)

    monkeypatch.setattr(ffmpeg, "probe", long_probe)
    long = video_signature(src)
    assert (long.interval, long.duration, long.times.tolist()) == (2.0, hours, [0.0, 2.0, 4.0])


@needs_ffmpeg
def test_a_wrong_length_cannot_grow_a_signature_past_the_limit(
    measured: Measured, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = measured.files["src"]
    monkeypatch.setattr(v, "SAMPLE_LIMIT", 5)
    thinned = video_signature(src)
    # 12 samples every 0.5 s become 3 every 2 s: every other one dropped, twice.
    assert (thinned.interval, thinned.times.tolist()) == (2.0, [0.0, 2.0, 4.0])


@needs_ffmpeg
def test_files_without_pictures_are_corrupt(measured: Measured, tmp_path: Path) -> None:
    src = measured.files["src"]
    sound = audio_only(src, tmp_path / "sound.mp4")
    with pytest.raises(ReaderError) as caught:
        video_signature(sound)
    assert caught.value.kind == "corrupt"
    noise = tmp_path / "noise.mp4"
    noise.write_bytes(np.random.default_rng(3).bytes(5000))
    with pytest.raises(ReaderError) as caught:
        video_signature(noise)
    assert caught.value.kind == "corrupt"


@needs_ffmpeg
def test_decoder_threads_reach_ffmpeg(measured: Measured, monkeypatch: pytest.MonkeyPatch) -> None:
    src = measured.files["src"]
    commands: list[list[str]] = []
    real = ffmpeg._stream

    def spy(cmd: list[str], **kwargs: object) -> object:
        commands.append(list(cmd))
        return real(cmd, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ffmpeg, "_stream", spy)
    assert len(video_signature(src, threads=3)) == 12
    decode = next(cmd for cmd in commands if "-vf" in cmd)
    at = decode.index("-threads")
    assert decode[at + 1] == "3" and at < decode.index("-i")
    with pytest.raises(ValueError):
        ffmpeg.frames(src, rate=2, width=8, height=8, threads=0)


def test_decoder_threads_share_the_cores(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(v.os, "cpu_count", lambda: 24)
    assert v.decoder_threads(2) == v.MAX_DECODER_THREADS
    assert v.decoder_threads(4) == 6
    monkeypatch.setattr(v.os, "cpu_count", lambda: 4)
    assert v.decoder_threads(2) == 2
    monkeypatch.setattr(v.os, "cpu_count", lambda: None)
    assert v.decoder_threads(2) == 1


# --------------------------------------------------------------------------- storage


def _signature(count: int, *, interval: float = 0.5, seed: int = 0) -> VideoSignature:
    rng = np.random.default_rng(seed)
    return VideoSignature(
        file_id=7,
        duration=count * interval,
        interval=interval,
        times=np.arange(count) * interval,
        phash=rng.integers(0, 2**63, count, dtype=np.uint64) * np.uint64(2) + np.uint64(1),
        dhash=rng.integers(0, 2**63, count, dtype=np.uint64),
        usable=rng.random(count) > 0.3,
    )


def test_a_signature_survives_storage() -> None:
    original = _signature(50)
    value = original.to_bytes()
    assert len(value) == 20 + 21 * 50
    back = VideoSignature.from_bytes(9, value)
    assert back.file_id == 9
    assert (back.duration, back.interval) == (original.duration, original.interval)
    for name in ("times", "phash", "dhash", "usable"):
        assert np.array_equal(getattr(back, name), getattr(original, name)), name
    assert back.phash.dtype == np.uint64 and back.times.dtype == np.float64
    empty = VideoSignature.from_bytes(1, _signature(0).to_bytes())
    assert len(empty) == 0 and empty.low_detail_share == 0.0


def test_stored_values_that_are_not_signatures_are_refused() -> None:
    value = _signature(3).to_bytes()
    for bad in (b"", value[:10], value[:-1], value + b"\x00"):
        with pytest.raises(ValueError):
            VideoSignature.from_bytes(1, bad)
    with pytest.raises(ValueError, match="flags"):
        VideoSignature.from_bytes(1, value[:-1] + b"\x04")
    backwards = bytearray(value)
    struct.pack_into(">I", backwards, 20, 999_999)  # the first time after the second
    with pytest.raises(ValueError, match="increasing"):
        VideoSignature.from_bytes(1, bytes(backwards))


def test_a_signature_checks_its_columns() -> None:
    good = _signature(4)
    with pytest.raises(ValueError):
        dataclasses.replace(good, usable=good.usable[:3])
    with pytest.raises(ValueError):
        dataclasses.replace(good, interval=0.0)
    with pytest.raises(ValueError):
        dataclasses.replace(good, times=good.times[::-1].copy())
    with pytest.raises(ValueError):
        dataclasses.replace(good, times=np.full(4, -1.0)).to_bytes()


# --------------------------------------------------------------------------- comparing


@st.composite
def signatures(draw: st.DrawFn) -> VideoSignature:
    """Random signatures: ms times (strictly increasing), any hashes, some low detail."""
    count = draw(st.integers(0, 25))
    millis = draw(st.lists(st.integers(0, 15_000), min_size=count, max_size=count, unique=True))
    hashes = st.lists(st.integers(0, 2**64 - 1), min_size=count, max_size=count)
    return VideoSignature(
        file_id=0,
        duration=15.0,
        interval=draw(st.sampled_from([0.25, 0.5, 1.0, 2.0, 3.7])),
        times=np.array(sorted(millis), dtype=np.float64) / 1000.0,
        phash=np.array(draw(hashes), dtype=np.uint64),
        dhash=np.array(draw(hashes), dtype=np.uint64),
        usable=np.array(draw(st.lists(st.booleans(), min_size=count, max_size=count)), bool),
    )


def _brute_force(a: VideoSignature, b: VideoSignature, offset: float) -> list[tuple[int, int]]:
    """``aligned_distances`` the slow way, one sample at a time, as (pHash, dHash) pairs."""
    result = []
    for row in range(len(a)):
        if not a.usable[row]:
            continue
        moment = a.times[row] + offset
        best: tuple[float, int] | None = None
        for other in range(len(b)):
            gap = abs(b.times[other] - moment)
            if best is None or gap < best[0]:
                best = (gap, other)
        if best is None or best[0] > b.interval / 2 or not b.usable[best[1]]:
            result.append((MISSING, MISSING))
            continue
        other = best[1]
        result.append(
            (
                (int(a.phash[row]) ^ int(b.phash[other])).bit_count(),
                (int(a.dhash[row]) ^ int(b.dhash[other])).bit_count(),
            )
        )
    return result


@settings(max_examples=300, deadline=None)
@given(
    a=signatures(),
    b=signatures(),
    offset=st.one_of(
        st.floats(-20, 20, allow_nan=False),
        st.integers(-40, 40).map(lambda n: n * 0.25),  # ties between two samples
    ),
)
def test_aligned_distances_match_a_brute_force_search(
    a: VideoSignature, b: VideoSignature, offset: float
) -> None:
    distances = aligned_distances(a, b, offset)
    assert distances.dtype == np.int16 and distances.shape == (2, int(a.usable.sum()))
    assert [tuple(pair) for pair in distances.T.tolist()] == _brute_force(a, b, offset)


def test_aligned_distances_follow_the_offset() -> None:
    long = _signature(40, seed=1)
    clip = dataclasses.replace(
        long,
        times=long.times[10:20] - long.times[10],
        phash=long.phash[10:20],
        dhash=long.dhash[10:20],
        usable=np.ones(10, bool),
    )
    at_offset = aligned_distances(clip, long, offset=5.0)
    usable_there = long.usable[10:20]
    assert (at_offset[:, usable_there] == 0).all()
    assert (at_offset[:, ~usable_there] == MISSING).all()
    elsewhere = aligned_distances(clip, long, offset=2.0)
    assert elsewhere[elsewhere != MISSING].min() > 0
    beyond = aligned_distances(clip, long, offset=100.0)
    assert (beyond == MISSING).all()
    with pytest.raises(ValueError):
        aligned_distances(clip, long, offset=float("nan"))


def test_nearest_samples_stay_within_half_an_interval() -> None:
    signature = _signature(4)  # 0.0, 0.5, 1.0, 1.5
    query = np.array([-0.3, -0.25, 0.0, 0.2, 0.25, 0.3, 1.5, 1.75, 1.76])
    assert nearest_samples(signature, query).tolist() == [-1, 0, 0, 0, 0, 1, 3, 3, -1]
    assert nearest_samples(_signature(0), query).tolist() == [-1] * len(query)


def test_the_frame_index_points_back_to_videos_and_samples() -> None:
    videos = [_signature(30, seed=1), _signature(0), _signature(20, seed=2)]
    index = frame_index(videos)
    usable = [np.flatnonzero(s.usable) for s in videos]
    assert len(index) == sum(len(rows) for rows in usable)
    assert index.ids.tolist() == list(range(len(index)))
    for entry in range(len(index)):
        signature = videos[index.videos[entry]]
        sample = index.samples[entry]
        assert signature.usable[sample]
        assert index.hashes[entry] == signature.phash[sample]
        assert index.times[entry] == signature.times[sample]
    # Usable as is by the hash index: a sample of the third video finds itself.
    hash_index = HashIndex(index.ids, index.hashes)
    wanted = videos[2].phash[usable[2][0]]
    found = set(hash_index.query(wanted, 0)[0].tolist())
    assert {(int(index.videos[i]), int(index.samples[i])) for i in found} == {
        (2, int(usable[2][0]))
    }
    assert len(frame_index([])) == 0 and len(frame_index([_signature(0)])) == 0
