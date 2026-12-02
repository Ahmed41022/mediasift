"""Planning reads EXIF first, even in a library never searched for similar pictures."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from mediasift.api import Library
from mediasift.db.metadata import MetadataRepo
from mediasift.jobs import JobContext
from mediasift.organize.metadata import ensure_metadata
from mediasift.readers.registry import default_readers
from tests.media.images import build_exif, save_jpeg, scene

TAKEN = datetime(2019, 3, 14, 15, 9, 26)


def _library(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "photos"
    target = root / "Sorted"
    target.mkdir(parents=True)
    # A name that says nothing and a modified time of today: only EXIF knows the date.
    save_jpeg(scene(3, (320, 240)), root / "DSC_0001.jpg", exif=build_exif(taken=TAKEN))
    save_jpeg(scene(4, (320, 240)), root / "notes.jpg")  # no EXIF date at all
    return root, target


def test_the_plan_uses_exif_without_a_similar_search(tmp_path: Path) -> None:
    root, target = _library(tmp_path)
    with Library.open(tmp_path / "lib") as lib:
        lib.add_root(root)
        lib.scan()
        plan = lib.organize_plan(target, "{year}/{month:02}/{name}{ext}")
    by_name = {f.path.name: f for f in plan.files}
    dated = by_name["DSC_0001.jpg"]
    assert dated.date_source == "exif"
    assert dated.destination.relative_to(target).as_posix() == "2019/03/DSC_0001.jpg"
    assert by_name["notes.jpg"].date_source == "modified"


def test_metadata_is_read_once_and_kept(tmp_path: Path) -> None:
    root, _target = _library(tmp_path)
    with Library.open(tmp_path / "lib") as lib:
        lib.add_root(root)
        lib.scan()
    from mediasift.db.connection import Database

    db = Database.open(tmp_path / "lib", write=True)
    try:
        readers = list(default_readers())
        assert ensure_metadata(db, JobContext(), readers) == 2
        assert ensure_metadata(db, JobContext(), readers) == 0  # nothing left to read
        rows = MetadataRepo(db).get_many(range(1, 10))
        assert any(meta.taken_at == TAKEN for meta in rows.values())
        assert all(meta is not None for meta in rows.values())
    finally:
        db.close()
