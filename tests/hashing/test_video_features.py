"""ensure_video_features and load_video_signatures: the library pass over videos."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

import numpy as np
import pytest

from mediasift.core import ffmpeg
from mediasift.core.errors import JobCancelled
from mediasift.core.types import FileRecord
from mediasift.db.features import FeaturesRepo, FeatureValue
from mediasift.hashing import video as v
from mediasift.hashing.video import (
    FEATURE_FRAMES,
    STAGE_VIDEOS,
    VIDEO_VERSION,
    VideoFeatureSummary,
    ensure_video_features,
    load_video_signatures,
    video_signature,
)
from mediasift.jobs.context import JobContext, Progress
from tests.match.library import Library
from tests.media.video import reencode, requires_ffmpeg, scene_video, truncated_video

F = TypeVar("F", bound=Callable[..., None])


def needs_ffmpeg(test: F) -> F:
    marked: F = pytest.mark.ffmpeg(requires_ffmpeg(test))
    return marked


GOOD = ("a.mp4", "a-copy.mp4", "b.mp4", "c.mkv")
BAD = ("cut.mp4", "noise.mov")


@pytest.fixture(autouse=True)
def _tools_on_path() -> Iterator[None]:
    ffmpeg.configure()
    yield
    ffmpeg.configure()


@dataclass(frozen=True)
class Kit:
    """Generated videos, made once and copied into each test's library."""

    folder: Path

    def copy_to(self, target: Path, names: tuple[str, ...]) -> None:
        target.mkdir(parents=True, exist_ok=True)
        for name in names:
            shutil.copy2(self.folder / name, target / name)


@pytest.fixture(scope="module")
def kit(tmp_path_factory: pytest.TempPathFactory) -> Kit:
    folder = tmp_path_factory.mktemp("video-kit")
    a = scene_video(folder / "a.mp4", 11, duration=3.0)
    reencode(a, folder / "a-copy.mp4")
    scene_video(folder / "b.mp4", 12, duration=3.0)
    scene_video(folder / "c.mkv", 13, duration=2.0)
    for n in range(4):
        scene_video(folder / f"more{n}.mp4", 20 + n, duration=1.0)
    truncated_video(a, folder / "cut.mp4", 0.5)
    (folder / "noise.mov").write_bytes(np.random.default_rng(5).bytes(4000))
    return Kit(folder)


def build(tmp_path: Path, lib: Library, kit: Kit, names: tuple[str, ...]) -> dict[str, FileRecord]:
    folder = tmp_path / "videos"
    kit.copy_to(folder, names)
    return lib.index(lib.add_root(folder))


def stored(lib: Library, records: dict[str, FileRecord]) -> set[str]:
    by_id = {record.id: rel for rel, record in records.items()}
    found = FeaturesRepo(lib.db).get_many(by_id, FEATURE_FRAMES, VIDEO_VERSION)
    return {by_id[file_id] for file_id in found}


class FrameSpy:
    """Counts ``ffmpeg.frames`` calls and runs a hook before each one."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.paths: list[Path] = []
        self.kwargs: list[dict[str, Any]] = []
        self.before: Callable[[Path], None] = lambda path: None
        real = ffmpeg.frames

        def frames(path: Path, **kwargs: Any) -> Iterator[ffmpeg.Frame]:
            self.paths.append(path)
            self.kwargs.append(kwargs)
            self.before(path)
            return real(path, **kwargs)

        monkeypatch.setattr(ffmpeg, "frames", frames)

    @property
    def names(self) -> set[str]:
        return {path.name for path in self.paths}


@needs_ffmpeg
def test_signatures_and_errors_are_stored_and_kept(
    tmp_path: Path, lib: Library, kit: Kit, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = build(tmp_path, lib, kit, GOOD + BAD)
    seen: list[Progress] = []
    summary = ensure_video_features(lib.db, JobContext(on_progress=seen.append))

    assert isinstance(summary, VideoFeatureSummary)
    assert (summary.computed, summary.unavailable, summary.changed) == (4, 0, set())
    assert sorted((i.path.name, i.kind, i.permanent) for i in summary.issues) == [
        ("cut.mp4", "corrupt", True),
        ("noise.mov", "corrupt", True),
    ]
    assert stored(lib, records) == set(GOOD)
    errors = FeaturesRepo(lib.db).errors(FEATURE_FRAMES, VIDEO_VERSION)
    assert {file_id for file_id, _ in errors} == {records[name].id for name in BAD}
    last = [p for p in seen if p.stage == STAGE_VIDEOS][-1]
    assert (last.done, last.total, last.errors) == (6, 6, 2)

    # What is loaded back is what the files give.
    loaded = load_video_signatures(lib.db, JobContext())
    assert [s.file_id for s in loaded] == sorted(records[name].id for name in GOOD)
    by_id = {s.file_id: s for s in loaded}
    direct = video_signature(records["a.mp4"].path)
    first = by_id[records["a.mp4"].id]
    assert np.array_equal(first.phash, direct.phash) and np.array_equal(first.times, direct.times)
    assert len(by_id[records["c.mkv"].id]) == 4

    # A second run decodes nothing: the good ones are current, the bad ones known.
    spy = FrameSpy(monkeypatch)
    again = ensure_video_features(lib.db, JobContext())
    assert (again.computed, again.issue_count, spy.paths) == (0, 0, [])


@needs_ffmpeg
def test_a_touched_video_is_computed_again(
    tmp_path: Path, lib: Library, kit: Kit, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "videos"
    kit.copy_to(folder, ("a.mp4", "b.mp4", "cut.mp4"))
    root = lib.add_root(folder)
    records = lib.index(root)
    ensure_video_features(lib.db, JobContext())
    for name in ("b.mp4", "cut.mp4"):
        path = records[name].path
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    lib.refresh(root, ["b.mp4", "cut.mp4"])
    spy = FrameSpy(monkeypatch)
    summary = ensure_video_features(lib.db, JobContext())
    assert summary.computed == 1 and summary.issue_count == 1
    assert spy.names == {"b.mp4"}  # the truncated file fails at the probe, before decoding
    assert stored(lib, records) == {"a.mp4", "b.mp4"}


@needs_ffmpeg
def test_a_video_changed_while_decoding_stores_nothing(
    tmp_path: Path, lib: Library, kit: Kit, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = build(tmp_path, lib, kit, ("a.mp4", "b.mp4"))
    victim = records["b.mp4"]
    spy = FrameSpy(monkeypatch)

    def grow(path: Path) -> None:
        if path.name == victim.path.name:
            with path.open("ab") as handle:
                handle.write(b"\x00" * 16)

    spy.before = grow
    summary = ensure_video_features(lib.db, JobContext())
    assert summary.changed == {victim.id}
    assert stored(lib, records) == {"a.mp4"}
    assert FeaturesRepo(lib.db).errors(FEATURE_FRAMES, VIDEO_VERSION) == []


@needs_ffmpeg
def test_without_ffmpeg_every_video_is_unavailable_and_nothing_is_stored(
    tmp_path: Path, lib: Library, kit: Kit
) -> None:
    build(tmp_path, lib, kit, GOOD + BAD)
    nowhere = tmp_path / "nowhere"
    ffmpeg.configure(str(nowhere / "ffmpeg"), str(nowhere / "ffprobe"))
    seen: list[Progress] = []
    summary = ensure_video_features(lib.db, JobContext(on_progress=seen.append))
    assert (summary.unavailable, summary.computed, summary.issue_count) == (6, 0, 0)
    assert summary.unavailable_reason is not None and "ffmpeg" in summary.unavailable_reason
    assert lib.db.execute("SELECT count(*) FROM features").fetchone()[0] == 0
    assert seen == []

    # Once ffmpeg is there again, they are all done.
    ffmpeg.configure()
    found = ensure_video_features(lib.db, JobContext())
    assert (found.unavailable, found.computed, found.issue_count) == (0, 4, 2)


@needs_ffmpeg
def test_cancel_keeps_finished_signatures_and_resumes(
    tmp_path: Path, lib: Library, kit: Kit, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = ("a.mp4", "b.mp4", *(f"more{n}.mp4" for n in range(4)))
    records = build(tmp_path, lib, kit, names)
    spy = FrameSpy(monkeypatch)
    job = JobContext()

    def cancel_on_the_third(path: Path) -> None:
        if len(spy.paths) == 3:
            job.cancel.cancel()

    spy.before = cancel_on_the_third
    with pytest.raises(JobCancelled):
        ensure_video_features(lib.db, job, workers=1)
    done = stored(lib, records)
    assert len(done) == 2
    assert FeaturesRepo(lib.db).errors(FEATURE_FRAMES, VIDEO_VERSION) == []

    spy.paths.clear()
    spy.before = lambda path: None
    summary = ensure_video_features(lib.db, JobContext())
    assert not spy.names & done  # finished work is not done again
    assert summary.computed == len(names) - 2
    assert stored(lib, records) == set(names)


@needs_ffmpeg
def test_decoding_uses_two_workers_and_shares_the_cores(
    tmp_path: Path, lib: Library, kit: Kit, monkeypatch: pytest.MonkeyPatch
) -> None:
    build(tmp_path, lib, kit, ("a.mp4", "b.mp4"))
    spy = FrameSpy(monkeypatch)
    workers: list[int] = []
    real = v.ensure_features

    def count_workers(*args: Any, **kwargs: Any) -> Any:
        workers.append(kwargs["workers"])
        return real(*args, **kwargs)

    monkeypatch.setattr(v, "ensure_features", count_workers)
    ensure_video_features(lib.db, JobContext())
    assert workers == [v.VIDEO_WORKERS]
    assert {kwargs["threads"] for kwargs in spy.kwargs} == {v.decoder_threads(v.VIDEO_WORKERS)}
    ensure_video_features(lib.db, JobContext(), workers=3, threads=1)
    assert workers == [v.VIDEO_WORKERS, 3]


def test_an_unreadable_stored_signature_is_left_out(
    tmp_path: Path, lib: Library, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "videos"
    folder.mkdir()
    (folder / "x.mp4").write_bytes(b"not decoded in this test")
    records = lib.index(lib.add_root(folder))
    record = records["x.mp4"]
    sig = record.signature
    FeaturesRepo(lib.db).put_many(
        [
            FeatureValue(
                record.id, FEATURE_FRAMES, VIDEO_VERSION, b"\x01\x02", sig.size, sig.mtime_ns
            )
        ]
    )
    assert load_video_signatures(lib.db, JobContext()) == []
    assert "unreadable video signature" in caplog.text
