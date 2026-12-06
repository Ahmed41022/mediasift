"""Audio fingerprints of generated files decoded by ffmpeg, and of a library's videos."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from itertools import combinations
from pathlib import Path

import numpy as np
import pytest

from mediasift.core import ffmpeg
from mediasift.core.errors import JobCancelled
from mediasift.core.types import FileRecord, MediaType
from mediasift.db.features import FeaturesRepo
from mediasift.db.roots import RootsRepo
from mediasift.hashing.audio_fp import (
    AUDIO_FP_VERSION,
    FEATURE_AFP,
    SAME_BER,
    STAGE_AUDIO,
    AudioMatch,
    Fingerprint,
    compare,
    ensure_audio_fingerprints,
    fingerprint_file,
    load_fingerprints,
    same_sound,
    sound_within,
)
from mediasift.jobs.context import JobContext, Progress
from tests.match.library import Library
from tests.media.audio import (
    melody,
    noise,
    requires_ffmpeg,
    resampled,
    silence,
    song,
    sound_video,
    trim_samples,
    write_wav,
)
from tests.media.video import make_video, truncated_video

pytestmark = [pytest.mark.ffmpeg, requires_ffmpeg]

RATE = 44100
LENGTH = 4.5
SEEDS = (1, 2)
LATER = 0.4
PART = (1.5, 2.5)  # start and length of the trimmed part, in seconds
MARGIN = 0.05
"""Distance every measured bit error rate must keep from :data:`SAME_BER`."""


@dataclass(frozen=True)
class Sounds:
    folder: Path
    originals: dict[str, Path]
    variants: dict[tuple[int, str], Path]
    pictures: dict[int, tuple[Path, Path]]
    parts: dict[int, Path]


def _variants(pool: Executor, folder: Path, seed: int, src: Path) -> dict[str, Future[Path]]:
    """The copies of one sound that must be recognised, made by ``pool``."""
    samples = song(seed, LENGTH, RATE)
    lead = np.concatenate([silence(LATER, RATE), samples])
    later = write_wav(folder / f"later{seed}.wav", lead, RATE)
    quiet = write_wav(folder / f"quiet{seed}.wav", samples * 0.5, RATE)
    video = partial(pool.submit, sound_video)
    return {
        "AAC 32k mp4": video(src, folder / f"aac{seed}.mp4", codec="aac", bitrate="32k"),
        "Opus 24k mkv": video(
            src, folder / f"opus{seed}.mkv", "life", codec="libopus", bitrate="24k"
        ),
        "MP3 32k mkv": video(
            src, folder / f"mp3{seed}.mkv", "testsrc2", codec="libmp3lame", bitrate="32k"
        ),
        "from 22050 Hz": pool.submit(resampled, src, folder / f"r22_{seed}.wav", 22050),
        "0.4 s later": video(later, folder / f"later{seed}.mp4", "life"),
        "-6 dB": video(quiet, folder / f"quiet{seed}.mp4", "testsrc2"),
    }


@pytest.fixture(scope="module")
def sounds(tmp_path_factory: pytest.TempPathFactory) -> Sounds:
    """Every file made once; ffmpeg runs in parallel, as each run is mostly waiting."""
    folder = tmp_path_factory.mktemp("sounds")
    originals = {
        f"song {s}": write_wav(folder / f"song{s}.wav", song(s, LENGTH, RATE), RATE)
        for s in (*SEEDS, 3)
    }
    originals |= {
        f"melody {s}": write_wav(folder / f"melody{s}.wav", melody(s, LENGTH, RATE), RATE)
        for s in (1, 2)
    }
    originals["noise"] = write_wav(folder / "noise.wav", noise(4, LENGTH, RATE), RATE)
    with ThreadPoolExecutor(8) as pool:
        variants, pictures, parts = {}, {}, {}
        for seed in SEEDS:
            src = originals[f"song {seed}"]
            for name, future in _variants(pool, folder, seed, src).items():
                variants[seed, name] = future
            pictures[seed] = (
                pool.submit(sound_video, src, folder / f"mandelbrot{seed}.mp4", "mandelbrot"),
                pool.submit(sound_video, src, folder / f"life{seed}.mp4", "life"),
            )
            cut = trim_samples(song(seed, LENGTH, RATE), *PART, rate=RATE)
            part = write_wav(folder / f"part{seed}.wav", cut, RATE)
            parts[seed] = pool.submit(sound_video, part, folder / f"part{seed}.mp4", "testsrc2")
    return Sounds(
        folder,
        originals,
        {key: future.result() for key, future in variants.items()},
        {seed: (a.result(), b.result()) for seed, (a, b) in pictures.items()},
        {seed: future.result() for seed, future in parts.items()},
    )


@pytest.fixture(scope="module")
def prints(sounds: Sounds) -> dict[Path, Fingerprint]:
    """The fingerprint of every generated file, computed once (in parallel)."""
    files = [
        *sounds.originals.values(),
        *sounds.variants.values(),
        *(p for pair in sounds.pictures.values() for p in pair),
        *sounds.parts.values(),
    ]
    with ThreadPoolExecutor(8) as pool:
        return dict(zip(files, pool.map(fingerprint_file, files), strict=True))


@pytest.fixture(autouse=True)
def _tools_on_path() -> Iterator[None]:
    ffmpeg.configure()
    yield
    ffmpeg.configure()


def _match(a: Fingerprint, b: Fingerprint) -> AudioMatch:
    found = compare(a, b, max_offset=None)
    assert found is not None
    return found


# --------------------------------------------------------------------------- same and different


def _same_rates(sounds: Sounds, prints: dict[Path, Fingerprint]) -> list[tuple[float, str]]:
    """Bit error rate of every copy that must be recognised, after checking it is."""
    rates = []
    for (seed, name), path in sounds.variants.items():
        match = _match(prints[sounds.originals[f"song {seed}"]], prints[path])
        expected = LATER if name == "0.4 s later" else 0.0
        assert abs(match.offset - expected) <= 0.05, (name, match)  # within one hop
        assert same_sound(match), (name, match)
        rates.append((round(match.ber, 3), f"song {seed}, {name}"))
    for seed, (first, second) in sounds.pictures.items():
        match = _match(prints[first], prints[second])
        assert same_sound(match) and match.offset == 0.0, match
        rates.append((round(match.ber, 3), f"song {seed}, mandelbrot vs life"))
    for seed, part in sounds.parts.items():
        match = _match(prints[part], prints[sounds.originals[f"song {seed}"]])
        assert abs(match.offset - PART[0]) <= 0.2, match
        assert sound_within(match) and not same_sound(match), match
        rates.append((round(match.ber, 3), f"song {seed}, trimmed part"))
    return sorted(rates, reverse=True)


def _different_rates(sounds: Sounds, prints: dict[Path, Fingerprint]) -> list[tuple[float, str]]:
    """Bit error rate of unrelated sounds at their best offset, after checking none matches."""
    pairs = [
        (x, y, prints[a], prints[b]) for (x, a), (y, b) in combinations(sounds.originals.items(), 2)
    ]
    for (seed, name), path in sounds.variants.items():
        for other, original in sounds.originals.items():
            if other != f"song {seed}":
                pairs.append((f"song {seed}, {name}", other, prints[path], prints[original]))
    rates = []
    for x, y, a, b in pairs:
        match = compare(a, b, max_offset=None)
        assert not same_sound(match) and not sound_within(match), (x, y, match)
        if match is not None:
            rates.append((round(match.ber, 3), f"{x} / {y}"))
    return sorted(rates)


def test_same_sound_is_recognised_and_different_sounds_are_not(
    sounds: Sounds, prints: dict[Path, Fingerprint]
) -> None:
    """Copies: other codecs, bitrates, containers, pictures, rates, volume, start, a part.

    The bit error rates measured here are where :data:`SAME_BER` comes from.
    """
    same = _same_rates(sounds, prints)
    different = _different_rates(sounds, prints)
    report = f"same sound (worst first): {same}\ndifferent sounds (closest first): {different[:10]}"
    assert same[0][0] <= SAME_BER - MARGIN, report
    assert different[0][0] >= SAME_BER + MARGIN, report


def test_progress_and_cancel_inside_a_file(sounds: Sounds) -> None:
    path = sounds.variants[1, "0.4 s later"]
    shares: list[float] = []
    fingerprint_file(path, progress=shares.append)
    assert len(shares) >= 4 and shares == sorted(shares) and shares[-1] == pytest.approx(1.0)

    calls: list[float] = []
    with pytest.raises(JobCancelled):
        fingerprint_file(path, cancelled=lambda: bool(calls), progress=calls.append)
    assert len(calls) == 1  # stopped at the next second


# --------------------------------------------------------------------------- the library


@pytest.fixture
def library(sounds: Sounds, tmp_path: Path, lib: Library) -> dict[str, FileRecord]:
    """Videos with the same sound, other sound, silence, no sound, a broken one, an audio file."""
    folder = tmp_path / "videos"
    folder.mkdir()
    shutil.copy(sounds.pictures[1][0], folder / "same_a.mp4")
    shutil.copy(sounds.variants[1, "Opus 24k mkv"], folder / "same_b.mkv")
    shutil.copy(sounds.pictures[2][1], folder / "other.mp4")
    quiet = write_wav(tmp_path / "silence.wav", silence(3.0, RATE), RATE)
    sound_video(quiet, folder / "silent.mp4", "life")
    make_video(folder / "mute.mp4", "mandelbrot", duration=2.0, audio=False)
    truncated_video(sounds.pictures[1][0], folder / "bad.mp4")
    shutil.copy(sounds.originals["melody 1"], folder / "voice.wav")
    return lib.index(lib.add_root(folder))


def _stored(lib: Library, records: dict[str, FileRecord]) -> dict[str, Fingerprint]:
    by_id = {record.id: rel for rel, record in records.items()}
    return {by_id[i]: fp for i, fp in load_fingerprints(lib.db, by_id).items()}


def test_library_videos_are_fingerprinted_once(
    library: dict[str, FileRecord], lib: Library
) -> None:
    seen: list[Progress] = []
    job = JobContext(on_progress=seen.append, max_rate=1e9)
    summary = ensure_audio_fingerprints(lib.db, job, workers=2)

    assert summary.computed == 5 and summary.no_sound == 2, summary
    assert [(i.path.name, i.kind, i.permanent) for i in summary.issues] == [
        ("bad.mp4", "corrupt", True)
    ]
    stored = _stored(lib, library)
    assert set(stored) == {"same_a.mp4", "same_b.mkv", "other.mp4", "silent.mp4", "mute.mp4"}
    assert not stored["silent.mp4"].has_sound and not stored["mute.mp4"].has_sound
    assert same_sound(compare(stored["same_a.mp4"], stored["same_b.mkv"], max_offset=1.0))
    assert not same_sound(compare(stored["same_a.mp4"], stored["other.mp4"], max_offset=None))
    errors = FeaturesRepo(lib.db).errors(FEATURE_AFP, AUDIO_FP_VERSION)
    assert [file_id for file_id, _ in errors] == [library["bad.mp4"].id]

    last = [p for p in seen if p.stage == STAGE_AUDIO][-1]
    videos = [r for r in library.values() if r.media_type is MediaType.VIDEO]
    assert (last.done, last.total, last.errors) == (6, 6, 1)
    assert last.bytes_done == last.bytes_total == sum(r.signature.size for r in videos)

    # Nothing left to do: the broken file and the files without sound are not read again.
    again = ensure_audio_fingerprints(lib.db, JobContext())
    assert (again.computed, again.issue_count, again.no_sound) == (0, 0, 0)

    # A changed file is read again; audio files only when asked for.
    path = library["same_b.mkv"].path
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 5_000_000_000))
    lib.refresh(RootsRepo(lib.db).get(library["same_b.mkv"].root_id), ["same_b.mkv"])
    assert ensure_audio_fingerprints(lib.db, JobContext()).computed == 1
    sound = ensure_audio_fingerprints(lib.db, JobContext(), media_types=[MediaType.AUDIO])
    assert sound.computed == 1 and "voice.wav" in _stored(lib, library)


def test_without_ffmpeg_nothing_is_read_or_stored(
    library: dict[str, FileRecord], lib: Library, tmp_path: Path
) -> None:
    nowhere = tmp_path / "nowhere"
    ffmpeg.configure(str(nowhere / "ffmpeg"), str(nowhere / "ffprobe"))
    summary = ensure_audio_fingerprints(lib.db, JobContext())
    assert (summary.computed, summary.issue_count, summary.unavailable) == (0, 0, 6)
    assert summary.problem is not None and "not found" in summary.problem
    assert _stored(lib, library) == {}
    lacking = FeaturesRepo(lib.db).iter_lacking(FEATURE_AFP, AUDIO_FP_VERSION, [MediaType.VIDEO])
    assert len(list(lacking)) == 6

    ffmpeg.configure()  # installed meanwhile: everything is done now
    assert ensure_audio_fingerprints(lib.db, JobContext()).computed == 5


def test_cancel_keeps_finished_files_and_resumes(
    library: dict[str, FileRecord], lib: Library
) -> None:
    def cancel_after_two(progress: Progress) -> None:
        if progress.stage == STAGE_AUDIO and progress.done >= 2:
            job.cancel.cancel()

    job = JobContext(on_progress=cancel_after_two)
    with pytest.raises(JobCancelled):
        ensure_audio_fingerprints(lib.db, job, workers=1)
    done = set(_stored(lib, library))
    assert 1 <= len(done) < 5, done  # two files were done, one may be the broken one

    summary = ensure_audio_fingerprints(lib.db, JobContext())
    assert summary.computed == 5 - len(done)
    assert set(_stored(lib, library)) == {
        "same_a.mp4",
        "same_b.mkv",
        "other.mp4",
        "silent.mp4",
        "mute.mp4",
    }
