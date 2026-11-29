"""ensure_image_features: perceptual features and metadata of a library's images."""

from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from mediasift.core.errors import JobCancelled, ReaderError
from mediasift.core.plugins import Reader
from mediasift.core.types import FileRecord, MediaMetadata
from mediasift.db.features import FeaturesRepo
from mediasift.db.metadata import MetadataRepo
from mediasift.hashing.images import ImageFeatureSummary, ReaderLookup, ensure_image_features
from mediasift.hashing.perceptual import (
    ALL_FEATURES,
    FEATURE_PHASH,
    FEATURE_PMETA,
    PERCEPTUAL_VERSION,
    PerceptualMeta,
    compute_features,
    hamming,
)
from mediasift.jobs.context import JobContext
from mediasift.readers.image import PillowReader
from mediasift.readers.registry import reader_for
from tests.match.library import Library
from tests.media.corrupt import truncated
from tests.media.images import VARIANTS, build_exif, save_jpeg, scene, to_bytes

SIZE = (240, 180)
TAKEN = datetime(2024, 5, 17, 9, 30, 12)


def _no_heif_library(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "pi_heif", None)  # an import now raises ImportError
    monkeypatch.setitem(sys.modules, "pillow_heif", None)


def build(tmp_path: Path, lib: Library, count: int = 3) -> dict[str, FileRecord]:
    """``count`` good pictures (the first with EXIF), a truncated one and a HEIC."""
    folder = tmp_path / "photos"
    exif = build_exif(taken=TAKEN, make="Acme", model="One")
    save_jpeg(scene(0, SIZE), folder / "p0.jpg", exif=exif)
    for n in range(1, count):
        save_jpeg(scene(n, SIZE), folder / f"p{n}.jpg")
    (folder / "rotated.jpg").write_bytes(VARIANTS["exif_rotated"](scene(0, SIZE)).data)
    (folder / "bad.jpg").write_bytes(truncated(to_bytes(scene(50, SIZE), "JPEG"), 0.3))
    (folder / "phone.heic").write_bytes(b"\x00\x00\x00\x18ftypheic" + bytes(64))
    return lib.index(lib.add_root(folder))


def run(lib: Library, lookup: ReaderLookup = reader_for) -> ImageFeatureSummary:
    return ensure_image_features(lib.db, JobContext(), reader_for=lookup, workers=2)


def stored(lib: Library, records: dict[str, FileRecord], feature: str = FEATURE_PHASH) -> set[str]:
    by_id = {record.id: rel for rel, record in records.items()}
    found = FeaturesRepo(lib.db).get_many(by_id, feature, PERCEPTUAL_VERSION)
    return {by_id[file_id] for file_id in found}


def test_features_errors_and_skipped_files(
    tmp_path: Path, lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_heif_library(monkeypatch)
    records = build(tmp_path, lib)
    summary = run(lib)

    good = {"p0.jpg", "p1.jpg", "p2.jpg", "rotated.jpg"}
    assert summary.computed == 4
    assert (summary.unavailable, summary.unavailable_extensions) == (1, {".heic"})
    assert [(i.path.name, i.kind, i.permanent) for i in summary.issues] == [
        ("bad.jpg", "truncated", True)
    ]
    for feature in ALL_FEATURES:
        assert stored(lib, records, feature) == good, feature
    features = FeaturesRepo(lib.db)
    errors = {file_id for file_id, _ in features.errors(FEATURE_PMETA, PERCEPTUAL_VERSION)}
    assert errors == {records["bad.jpg"].id}

    # The stored values are what the hasher computes from the reader's picture.
    path = records["p1.jpg"].path
    expected = compute_features(PillowReader().load_image(path, 512))
    assert (
        features.get(records["p1.jpg"].id, FEATURE_PHASH, PERCEPTUAL_VERSION)
        == expected[FEATURE_PHASH]
    )
    upright = features.get(records["p0.jpg"].id, FEATURE_PHASH, PERCEPTUAL_VERSION)
    turned = features.get(records["rotated.jpg"].id, FEATURE_PHASH, PERCEPTUAL_VERSION)
    assert upright is not None and turned is not None and hamming(upright, turned) <= 4
    pmeta = features.get(records["p2.jpg"].id, FEATURE_PMETA, PERCEPTUAL_VERSION)
    assert pmeta is not None and not PerceptualMeta.from_bytes(pmeta).low_detail

    # Metadata came along in the same pass.
    assert summary.metadata == 4
    meta = MetadataRepo(lib.db).get_many(r.id for r in records.values())
    assert {rel for rel, r in records.items() if r.id in meta} == good
    first = meta[records["p0.jpg"].id]
    assert (first.width, first.height, first.taken_at) == (*SIZE, TAKEN)
    assert (first.camera_make, first.camera_model) == ("Acme", "One")
    assert (meta[records["rotated.jpg"].id].width, meta[records["rotated.jpg"].id].height) == SIZE

    # Nothing is left to do, the corrupt picture is not tried again, the HEIC still waits.
    again = run(lib)
    assert (again.computed, again.issue_count, again.unavailable) == (0, 0, 1)
    lacking = FeaturesRepo(lib.db).iter_lacking(FEATURE_PHASH, PERCEPTUAL_VERSION)
    assert [r.path.name for r in lacking] == ["phone.heic"]


class Proxy:
    """The Pillow reader, with hooks around its calls."""

    name = "pillow"
    version = 1

    def __init__(self) -> None:
        self.inner = PillowReader()
        self.extensions = self.inner.extensions
        self.loaded: list[Path] = []
        self.on_load: Callable[[Path], None] = lambda path: None
        self.metadata_error: ReaderError | None = None

    def available(self) -> bool:
        return True

    def read_metadata(self, path: Path) -> MediaMetadata:
        if self.metadata_error is not None:
            raise self.metadata_error
        return self.inner.read_metadata(path)

    def load_image(self, path: Path, max_side: int) -> Image.Image:
        self.loaded.append(path)
        self.on_load(path)
        return self.inner.load_image(path, max_side)


def _lookup(proxy: Proxy) -> ReaderLookup:
    def find(path: Path) -> Reader | None:
        found = reader_for(path)
        return proxy if found is not None and found.name == proxy.name else found

    return find


def test_cancel_keeps_finished_work_and_resumes(
    tmp_path: Path, lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_heif_library(monkeypatch)
    records = build(tmp_path, lib, count=8)
    proxy = Proxy()
    job = JobContext()

    def cancel_after_three(path: Path) -> None:
        if len(proxy.loaded) == 3:
            job.cancel.cancel()

    proxy.on_load = cancel_after_three
    with pytest.raises(JobCancelled):
        ensure_image_features(lib.db, job, reader_for=_lookup(proxy), workers=1)
    done = stored(lib, records)
    assert 1 <= len(done) <= 3
    meta = MetadataRepo(lib.db).get_many(r.id for r in records.values())
    assert {rel for rel, r in records.items() if r.id in meta} == done

    proxy.loaded.clear()
    proxy.on_load = lambda path: None
    summary = run(lib, _lookup(proxy))
    loaded = {path.name for path in proxy.loaded}
    assert not loaded & done  # finished work is not done again
    assert stored(lib, records) == {f"p{n}.jpg" for n in range(8)} | {"rotated.jpg"}
    assert summary.computed + len(done) == 9


def test_a_file_changed_meanwhile_stores_nothing(
    tmp_path: Path, lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_heif_library(monkeypatch)
    records = build(tmp_path, lib, count=2)
    victim = records["p1.jpg"]
    proxy = Proxy()

    def rewrite(path: Path) -> None:
        if path.name == victim.path.name:
            save_jpeg(scene(99, (100, 80)), path)

    proxy.on_load = rewrite
    summary = run(lib, _lookup(proxy))
    assert summary.changed == {victim.id}
    assert "p1.jpg" not in stored(lib, records)
    assert MetadataRepo(lib.db).get(victim.id) is None
    assert "p0.jpg" in stored(lib, records)


def test_unreadable_metadata_does_not_fail_the_picture(
    tmp_path: Path, lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_heif_library(monkeypatch)
    records = build(tmp_path, lib, count=1)
    proxy = Proxy()
    proxy.metadata_error = ReaderError("odd header", kind="corrupt")
    summary = run(lib, _lookup(proxy))
    assert (summary.computed, summary.metadata) == (2, 0)
    assert stored(lib, records) == {"p0.jpg", "rotated.jpg"}
