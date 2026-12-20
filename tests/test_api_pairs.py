"""Phone pairs through the facade: companions, "goes with" in plans, and what history shows.

A Live Photo in folder A and a byte copy of it in folder B (``fake_live_photo``: nothing reads
the movie, so no ffmpeg). The user keeps A's still and removes B's, which takes B's movie along.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from mediasift import api
from mediasift.actions.backends.base import RemovalRequest, StoredFile
from mediasift.actions.backends.quarantine import QuarantineBackend
from mediasift.api import EXACT, Library
from tests.media.phone import fake_live_photo

A_STILL, A_MOTION = "A/IMG_0001.JPG", "A/IMG_0001.MOV"
B_STILL, B_MOTION = "B/IMG_0001.JPG", "B/IMG_0001.MOV"


@pytest.fixture
def media(tmp_path: Path) -> Path:
    folder = tmp_path / "media"
    fake_live_photo(folder / "A").copy_to(folder / "B")
    return folder


@pytest.fixture
def lib(media: Path, tmp_path: Path) -> Iterator[Library]:
    """The stills' group decided by the user: A's kept, B's removed."""
    with Library.open(tmp_path / "library") as library:
        library.add_root(media)
        library.scan()
        library.find_exact()
        group = next(g for g in library.iter_groups(EXACT) if g.members[0].path.suffix == ".JPG")
        ids = {m.path.relative_to(media).as_posix(): m.file_id for m in group.members}
        library.decide_many(group.id, {ids[A_STILL]: "keep", ids[B_STILL]: "remove"})
        yield library


def file_id(lib: Library, media: Path, rel: str) -> int:
    return next(
        m.file_id for g in lib.iter_groups(EXACT) for m in g.members if m.path == media / rel
    )


def test_the_plan_says_what_the_movie_goes_with(lib: Library, media: Path) -> None:
    plan = lib.plan(EXACT)
    files = {f.path: f for f in plan.files}
    assert set(files) == {media / B_STILL, media / B_MOTION}
    motion = files[media / B_MOTION]
    assert motion.goes_with == media / B_STILL
    assert motion.reason.startswith("motion part of the Live Photo")
    still = files[media / B_STILL]
    assert (still.goes_with, still.reason) == (None, "")


def test_file_details_name_the_companion(lib: Library, media: Path) -> None:
    still, motion = file_id(lib, media, B_STILL), file_id(lib, media, B_MOTION)
    [other] = lib.file_details(still).companions
    assert (other.file_id, other.path, other.kind, other.role) == (
        motion,
        media / B_MOTION,
        "live_photo",
        "motion",
    )
    [back] = lib.file_details(motion).companions
    assert (back.file_id, back.role) == (still, "primary")


def test_history_shows_the_pair_removed_and_brought_back(lib: Library, media: Path) -> None:
    _, applied = lib.apply(EXACT)
    assert applied.count(api.DONE) == 2
    [removal] = lib.history()
    assert (removal.kind, removal.state) == ("remove", "done")
    assert removal.summary["counts"][api.DONE] == 2
    undone = lib.undo()
    assert undone.count(api.DONE) == 2
    latest, earlier = lib.history()
    assert (latest.kind, latest.state, earlier.id) == ("undo", "done", removal.id)
    assert (media / B_STILL).exists() and (media / B_MOTION).exists()


def test_a_still_taken_back_shows_as_a_failed_removal_and_its_undo(
    lib: Library, media: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = QuarantineBackend.remove

    def refuse_movies(self: QuarantineBackend, request: RemovalRequest) -> StoredFile:
        if request.planned.src.suffix == ".MOV":
            raise api.ActionError("the disk said no")
        return real(self, request)

    monkeypatch.setattr(QuarantineBackend, "remove", refuse_movies)
    _, applied = lib.apply(EXACT)
    states = {r.path.name: (r.state, r.message) for r in applied.results}
    assert states["IMG_0001.MOV"][0] == api.FAILED
    still_state, still_message = states["IMG_0001.JPG"]
    assert still_state == api.SKIPPED and still_message.startswith("put back:")
    take_back, removal = lib.history()
    assert (removal.kind, removal.state) == ("remove", "failed")
    assert (take_back.kind, take_back.state) == ("undo", "done")
    assert take_back.summary.get("undo_of") == removal.id
    assert (media / B_STILL).exists() and (media / B_MOTION).exists()
