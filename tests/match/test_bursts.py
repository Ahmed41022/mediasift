"""BurstMatcher: shots of one moment from one camera, on generated pictures with EXIF."""

from __future__ import annotations

import shutil
from collections.abc import Iterable
from dataclasses import fields, replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from mediasift.core.errors import JobCancelled
from mediasift.core.types import MatchGroup, MatchKind, MediaMetadata, Root
from mediasift.db.connection import Database
from mediasift.db.matches import MatchesRepo
from mediasift.db.metadata import MetadataRepo
from mediasift.jobs.context import JobContext
from mediasift.match import bursts as bursts_module
from mediasift.match.bursts import BurstMatcher, BurstResult
from mediasift.match.exact import ExactMatcher
from mediasift.match.similar import ImageFeatures, SimilarImageMatcher
from tests.match.library import Library
from tests.media.images import build_exif, save_jpeg, scene, similar_scene

SIZE = (320, 240)
START = datetime(2024, 7, 1, 18, 30, 0)


@pytest.fixture
def root(tmp_path: Path, lib: Library) -> Root:
    return lib.add_root(tmp_path / "photos")


def shoot(
    folder: Path,
    name: str,
    seed: int,
    shift: int,
    seconds: float,
    camera: tuple[str, str] | None = ("Acme", "Snap 5"),
) -> Path:
    """One shot of scene ``seed``: ``shift`` 0 is the scene itself, more is a later frame."""
    image = scene(seed, SIZE) if shift == 0 else similar_scene(seed, shift, SIZE)
    make, model = camera if camera is not None else (None, None)
    taken = None if seconds < 0 else START + timedelta(seconds=seconds)
    exif = build_exif(taken=taken, make=make, model=model)
    return save_jpeg(image, folder / name, exif=exif)


def bursts(lib: Library, seconds: int = 5) -> BurstResult:
    return BurstMatcher(lib.db, burst_seconds=seconds, workers=2).run(JobContext())


def stored(lib: Library) -> list[MatchGroup]:
    return list(MatchesRepo(lib.db).iter_groups(MatchKind.BURST))


def named(lib: Library, root: Root) -> list[list[str]]:
    """Stored bursts as lists of names in shooting order."""
    names = {r.id: rel for rel, r in lib.records(root).items()}
    return sorted([names[m.file_id] for m in group.members] for group in stored(lib))


def test_shots_seconds_apart_are_a_burst(lib: Library, root: Root) -> None:
    for n, (shift, seconds) in enumerate([(0, 0), (6, 1), (10, 2), (14, 4)]):
        shoot(root.path, f"IMG_{n}.jpg", 1, shift, seconds)
    shoot(root.path, "later.jpg", 1, 8, 30)  # same subject, but half a minute later
    lib.index(root)
    result = bursts(lib)
    assert (result.groups, result.shots, result.dated) == (1, 4, 5)
    assert named(lib, root) == [["IMG_0.jpg", "IMG_1.jpg", "IMG_2.jpg", "IMG_3.jpg"]]
    (group,) = stored(lib)
    assert [m.distance for m in group.members] == [0, 1, 2, 4]
    assert group.members[0].evidence == {"camera": "Acme Snap 5", "seconds": 0}
    assert set(group.members[1].evidence) == {"camera", "seconds", "phash", "colour"}
    assert 0 < group.confidence <= 1
    # Bursts are for the user to pick from: nothing is decided here.
    assert MatchesRepo(lib.db).decisions(group.id) == {}


def test_gaps_are_between_consecutive_shots(lib: Library, root: Root) -> None:
    """Four shots 4 s apart are one burst of 12 s; a 10 s pause splits."""
    for n, seconds in enumerate([0, 4, 8, 12, 22, 26]):
        shoot(root.path, f"IMG_{n}.jpg", 2, 6 + n % 2 * 4, seconds)
    lib.index(root)
    bursts(lib)
    assert named(lib, root) == [
        ["IMG_0.jpg", "IMG_1.jpg", "IMG_2.jpg", "IMG_3.jpg"],
        ["IMG_4.jpg", "IMG_5.jpg"],
    ]
    bursts(lib, seconds=3)
    assert named(lib, root) == []


def test_ten_seconds_apart_is_no_burst(lib: Library, root: Root) -> None:
    shoot(root.path, "a.jpg", 3, 0, 0)
    shoot(root.path, "b.jpg", 3, 6, 10)
    lib.index(root)
    assert bursts(lib).groups == 0
    assert bursts(lib, seconds=10).groups == 1


def test_a_new_subject_starts_a_new_burst(lib: Library, root: Root) -> None:
    shoot(root.path, "a1.jpg", 4, 0, 0)
    shoot(root.path, "a2.jpg", 4, 6, 1)
    shoot(root.path, "b1.jpg", 5, 0, 2)
    shoot(root.path, "b2.jpg", 5, 6, 3)
    lib.index(root)
    bursts(lib)
    assert named(lib, root) == [["a1.jpg", "a2.jpg"], ["b1.jpg", "b2.jpg"]]


def test_different_cameras_are_no_burst(lib: Library, root: Root) -> None:
    shoot(root.path, "a.jpg", 6, 0, 0, ("Acme", "Snap 5"))
    shoot(root.path, "b.jpg", 6, 6, 1, ("Acme", "Snap 6"))
    shoot(root.path, "c.jpg", 6, 10, 2, ("Other", "Snap 5"))
    shoot(root.path, "d.jpg", 6, 3, 3, ("ACME ", "snap  5"))  # the first camera, spelt otherwise
    lib.index(root)
    bursts(lib)
    assert named(lib, root) == [["a.jpg", "d.jpg"]]


def test_unknown_cameras_only_in_one_folder(lib: Library, root: Root) -> None:
    shoot(root.path / "x", "a.jpg", 7, 0, 0, None)
    shoot(root.path / "x", "b.jpg", 7, 6, 1, None)
    shoot(root.path / "y", "c.jpg", 7, 10, 2, None)
    shoot(root.path / "y", "d.jpg", 7, 14, 2, ("Acme", "Snap 5"))  # known: not with c
    lib.index(root)
    bursts(lib)
    assert named(lib, root) == [["x/a.jpg", "x/b.jpg"]]


def test_missing_dates_are_never_a_burst(lib: Library, root: Root) -> None:
    shoot(root.path, "a.jpg", 8, 0, -1)
    shoot(root.path, "b.jpg", 8, 6, -1)
    shoot(root.path, "c.jpg", 8, 10, 1)
    lib.index(root)
    result = bursts(lib)
    assert (result.groups, result.dated) == (0, 1)


def test_copies_count_once_and_similar_groups_are_independent(lib: Library, root: Root) -> None:
    for n, seconds in enumerate([0, 1, 2]):
        shoot(root.path / "camera", f"IMG_{n}.jpg", 9, 6 * n, seconds)
    shutil.copytree(root.path / "camera", root.path / "backup")
    lib.index(root)
    ExactMatcher(lib.db).run(JobContext())
    SimilarImageMatcher(lib.db).run(JobContext())
    similar_before = list(MatchesRepo(lib.db).iter_groups(MatchKind.SIMILAR_IMAGE))
    bursts(lib)
    # One copy of each shot stands for both: the one with the smaller id, whichever folder.
    (burst,) = named(lib, root)
    assert [name.split("/")[1] for name in burst] == ["IMG_0.jpg", "IMG_1.jpg", "IMG_2.jpg"]
    assert len({name.split("/")[0] for name in burst}) == 1
    assert list(MatchesRepo(lib.db).iter_groups(MatchKind.SIMILAR_IMAGE)) == similar_before


def test_pictures_looked_at_in_parts_give_the_same_bursts(
    lib: Library, root: Root, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy with the lowest id counts, also when the others come in a later part, and
    whatever the order of the features."""
    for n in range(3):
        shoot(root.path / "camera", f"IMG_{n}.jpg", 9, 6 * n, n)
    shutil.copytree(root.path / "camera", root.path / "backup")
    lib.index(root)
    ExactMatcher(lib.db).run(JobContext())
    bursts(lib)
    whole = [group.members for group in stored(lib)]
    load = bursts_module.load_image_features

    def turned_round(db: Database, job: JobContext) -> ImageFeatures:
        found = load(db, job)
        names = [field.name for field in fields(found)]
        return replace(found, **{name: getattr(found, name)[::-1] for name in names})

    monkeypatch.setattr(bursts_module, "load_image_features", turned_round)
    monkeypatch.setattr(bursts_module, "_TOGETHER", 2)
    bursts(lib)
    assert [group.members for group in stored(lib)] == whole
    ids = sorted(record.id for record in lib.records(root).values())
    assert sorted(member.file_id for member in whole[0]) == ids[:3]


def test_a_cancel_is_answered_between_two_parts(
    lib: Library, root: Root, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(4):
        shoot(root.path, f"IMG_{n}.jpg", 9, 6 * n, n)
    lib.index(root)
    bursts(lib)
    before = stored(lib)
    job, parts = JobContext(), []
    get_many = bursts_module.MetadataRepo.get_many

    def counted(repo: MetadataRepo, file_ids: Iterable[int]) -> dict[int, MediaMetadata]:
        parts.append(1)
        job.cancel.cancel()
        return get_many(repo, file_ids)

    monkeypatch.setattr(bursts_module.MetadataRepo, "get_many", counted)
    monkeypatch.setattr(bursts_module, "_TOGETHER", 1)
    with pytest.raises(JobCancelled):
        BurstMatcher(lib.db, workers=2).run(job)
    assert len(parts) == 1
    assert stored(lib) == before != []


def test_negative_gap_is_refused(lib: Library) -> None:
    with pytest.raises(ValueError):
        BurstMatcher(lib.db, burst_seconds=-1)
