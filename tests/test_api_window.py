"""The facade calls the window uses: one group, counts, file details, pixels."""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest

from mediasift import api
from mediasift.api import Library
from mediasift.core.errors import ConfigError, LibraryError, ReaderError
from tests.media.images import build_exif, save_jpeg, save_png, scene
from tests.media.tree import Expected, build_tree


@pytest.fixture
def library(tmp_path: Path) -> Iterator[Library]:
    with Library.open(tmp_path / "lib") as lib:
        yield lib


@pytest.fixture
def pictures(tmp_path: Path) -> Path:
    root = tmp_path / "pics"
    taken = datetime(2024, 5, 1, 10, 30, 0)
    img = scene(7, (640, 480))
    save_jpeg(
        img, root / "a.jpg", quality=92, exif=build_exif(make="Acme", model="Snap 5", taken=taken)
    )
    save_jpeg(img.resize((320, 240)), root / "b.jpg", quality=70)
    return root


def test_group_returns_one_stored_group(library: Library, tmp_path: Path) -> None:
    tree: Expected = build_tree(tmp_path / "media")
    library.add_root(tree.root)
    library.scan()
    library.find_exact()
    first = library.list_groups(limit=1).groups[0]
    assert library.group(first.id) == first
    with pytest.raises(LibraryError):
        library.group(10**9)


def test_the_tally_is_that_of_every_group_in_turn(library: Library, tmp_path: Path) -> None:
    pytest.importorskip("PySide6")
    from mediasift.gui.review import Tally, read_tally, tally_of
    from mediasift.jobs.context import JobContext

    def in_turn() -> Tally:
        total = Tally()
        for group in library.iter_groups():
            total = total + tally_of(group)
        return total

    assert library.decision_tally() == api.DecisionTally(0, 0, 0)
    tree: Expected = build_tree(tmp_path / "media")
    path = tree.duplicate_groups[0].paths[1]
    path.with_stem(f"{path.stem} linked").hardlink_to(path)
    library.add_root(tree.root)
    library.scan()
    library.find_exact()
    assert library.decision_tally() == api.DecisionTally(0, 0, 0)
    library.suggest()
    group = next(g for g in library.iter_groups() if any(m.hardlink_of for m in g.members))
    # A name of a hard-linked file that is to go frees nothing; an undecided file is no choice.
    for member in group.members:
        library.decide(group.id, member.file_id, "remove")
    other = next(g for g in library.iter_groups() if g.id != group.id)
    for member in other.members:
        library.decide(other.id, member.file_id, "undecided")
    found = read_tally(api.EXACT)(library, JobContext())
    assert found == in_turn()
    assert found.groups == library.count_groups().groups - 1 and found.files > 1 < found.size
    assert library.decision_tally(api.SIMILAR) == api.DecisionTally(0, 0, 0)
    with pytest.raises(ConfigError):
        library.decision_tally("nothing")


def test_count_groups_by_kind(library: Library, tmp_path: Path) -> None:
    empty = library.count_groups(api.SIMILAR)
    assert (empty.groups, empty.reclaimable_bytes, empty.searched_at) == (0, 0, None)
    tree: Expected = build_tree(tmp_path / "media")
    library.add_root(tree.root)
    library.scan()
    summary = library.find_exact()
    count = library.count_groups(api.EXACT)
    assert count.kind == api.EXACT
    assert (count.groups, count.reclaimable_bytes) == (summary.groups, summary.reclaimable_bytes)
    assert count.searched_at is not None
    with pytest.raises(ConfigError):
        library.count_groups("nonsense")


def test_file_details_include_what_the_reader_found(library: Library, pictures: Path) -> None:
    library.add_root(pictures)
    library.scan()
    library.find_similar()
    group = library.list_groups(api.SIMILAR).groups[0]
    by_name = {m.path.name: m for m in group.members}
    details = library.file_details(by_name["a.jpg"].file_id)
    assert type(details).__module__ == "mediasift.api"
    assert dataclasses.is_dataclass(details)
    assert details.path.name == "a.jpg" and details.media_type == "image"
    assert details.status == "present"
    assert (details.width, details.height) == (640, 480)
    assert (details.camera_make, details.camera_model) == ("Acme", "Snap 5")
    assert details.taken_at is not None and details.taken_at.year == 2024
    other = library.file_details(by_name["b.jpg"].file_id)
    assert (other.width, other.height, other.camera_make) == (320, 240, None)


def test_file_details_without_metadata(library: Library, tmp_path: Path) -> None:
    tree: Expected = build_tree(tmp_path / "media")
    library.add_root(tree.root)
    library.scan()
    library.find_exact()
    member = library.list_groups().groups[0].members[0]
    details = library.file_details(member.file_id)
    assert details.size == member.size and details.path == member.path
    with pytest.raises(LibraryError):
        library.file_details(10**9)


def test_load_image_is_reduced_upright_rgb(tmp_path: Path) -> None:
    path = save_jpeg(scene(3, (800, 400)), tmp_path / "wide.jpg", exif=build_exif(orientation=6))
    image = api.load_image(path, max_side=200)
    # Orientation 6 turns the picture a quarter, so it comes out tall.
    assert max(image.width, image.height) <= 200 and image.height > image.width
    assert len(image.rgb) == image.width * image.height * 3


def test_load_image_converts_other_modes(tmp_path: Path) -> None:
    path = save_png(scene(4, (64, 32)).convert("RGBA"), tmp_path / "alpha.png")
    image = api.load_image(path, max_side=512)
    assert (image.width, image.height) == (64, 32)
    assert len(image.rgb) == 64 * 32 * 3


def test_load_image_errors(tmp_path: Path) -> None:
    text = tmp_path / "notes.txt"
    text.write_text("hello", encoding="utf-8")
    with pytest.raises(ReaderError) as unsupported:
        api.load_image(text)
    assert unsupported.value.kind == "unsupported"
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"\xff\xd8\xff\xe0 not really")
    with pytest.raises(ReaderError):
        api.load_image(broken)
    with pytest.raises(ValueError):
        api.load_image(broken, max_side=0)


def test_load_image_from_other_threads(tmp_path: Path) -> None:
    paths = [save_jpeg(scene(i, (300, 200)), tmp_path / f"{i}.jpg") for i in range(4)]
    sizes: list[tuple[int, int]] = []
    lock = threading.Lock()

    def work(path: Path) -> None:
        image = api.load_image(path, max_side=100)
        with lock:
            sizes.append((image.width, image.height))

    threads = [threading.Thread(target=work, args=(p,)) for p in paths]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(sizes) == 4 and all(w == 100 and h < 100 for w, h in sizes)


def test_the_window_types_are_exported() -> None:
    for name in ("FileDetails", "GroupCount", "ImageData", "ReaderError", "load_image"):
        assert name in api.__all__ and hasattr(api, name)


@pytest.fixture
def suggested(library: Library, tmp_path: Path) -> api.GroupInfo:
    tree: Expected = build_tree(tmp_path / "media")
    library.add_root(tree.root)
    library.scan()
    library.find_exact()
    library.suggest(api.EXACT)
    return library.list_groups(limit=1).groups[0]


def test_decide_many_is_all_or_nothing(library: Library, suggested: api.GroupInfo) -> None:
    first, *others = suggested.members
    choices = {first.file_id: "keep", **{m.file_id: "remove" for m in others}}
    after = library.decide_many(suggested.id, choices, reason="mine")
    assert {m.file_id: (m.decision, m.decided_by, m.reason) for m in after.members} == {
        fid: (choice, "user", "mine") for fid, choice in choices.items()
    }
    with pytest.raises(ConfigError):
        library.decide_many(suggested.id, {first.file_id: "maybe"})
    with pytest.raises(LibraryError):
        library.decide_many(suggested.id, {first.file_id: "remove", 10**9: "keep"})
    assert library.group(suggested.id) == after  # nothing changed by the failed calls


def test_restore_decisions_brings_suggestions_back(
    library: Library, suggested: api.GroupInfo
) -> None:
    before = library.group(suggested.id)
    assert all(m.decided_by == "auto" for m in before.members if m.decision)
    library.decide_many(suggested.id, {m.file_id: "undecided" for m in before.members})
    restored = library.restore_decisions(before)
    assert restored == before
    bare = api.GroupInfo(
        before.id,
        before.kind,
        before.size,
        before.reclaimable_bytes,
        tuple(
            dataclasses.replace(m, decision=None, decided_by=None, reason="")
            for m in before.members
        ),
    )
    assert all(m.decision is None for m in library.restore_decisions(bare).members)
    with pytest.raises(LibraryError):
        library.restore_decisions(dataclasses.replace(before, id=10**9))
