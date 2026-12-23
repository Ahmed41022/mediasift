"""A group with more files than are shown side by side: every file can be reached and decided."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from mediasift.api import Library
from mediasift.gui.review import SHOWN_FILES, ReviewPage
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.gui.review_support import current_names, make_page, press, stored

COPIES = 2 * SHOWN_FILES + 3


@pytest.fixture
def library_dir(tmp_path: Path) -> Path:
    media = tmp_path / "media"
    media.mkdir()
    for number in range(COPIES):
        (media / f"copy {number:02}.jpg").write_bytes(b"the same content")
    for name in ("a.jpg", "b.jpg"):
        (media / name).write_bytes(b"a pair")
    folder = tmp_path / "library"
    with Library.open(folder) as library:
        library.add_root(media)
        library.scan()
        library.find_exact()
    return folder


@pytest.fixture
def page(qtbot: QtBot, worker: LibraryWorker) -> Iterator[ReviewPage]:
    yield make_page(qtbot, worker)


def all_names(page: ReviewPage) -> list[str]:
    """The files of the selected group in its order, which is that of the scan."""
    group = page.groups.current_group()
    assert group is not None and len(group.members) == COPIES
    return [member.path.name for member in group.members]


def current(page: ReviewPage) -> str:
    return current_names(page)[page.compare.current_index]


def test_the_arrows_go_through_all_files(qtbot: QtBot, page: ReviewPage) -> None:
    names = all_names(page)
    assert current_names(page) == names[:SHOWN_FILES]
    assert page.part.isVisible()
    assert f"1 to {SHOWN_FILES} of {COPIES}" in page.part.text()
    assert page.compare.text.text().startswith(f"{COPIES} files")
    seen = [current(page)]
    for _ in range(COPIES):  # once more than there are files: the last one stays
        press(qtbot, page, Qt.Key.Key_Right)
        seen.append(current(page))
    assert seen == [*names, names[-1]]
    assert f"{2 * SHOWN_FILES + 1} to {COPIES} of {COPIES}" in page.part.text()
    for _ in range(COPIES):
        press(qtbot, page, Qt.Key.Key_Left)
    assert current(page) == names[0]
    qtbot.waitUntil(lambda: len(page.compare.details) == SHOWN_FILES, timeout=WAIT_MS)


def test_keep_marks_the_files_that_are_not_shown_too(
    qtbot: QtBot, page: ReviewPage, worker: LibraryWorker
) -> None:
    names, group = all_names(page), page.compare.group
    assert group is not None
    for _ in range(SHOWN_FILES + 1):
        press(qtbot, page, Qt.Key.Key_Right)
    kept = current(page)
    press(qtbot, page, Qt.Key.Key_K)
    decided = {m.path.name: m.decision for m in stored(qtbot, worker, group.id).members}
    assert len(decided) == COPIES
    assert [name for name, choice in decided.items() if choice != "remove"] == [kept]
    # The same files stay on screen, with their new decisions.
    assert current_names(page) == names[SHOWN_FILES : 2 * SHOWN_FILES] and current(page) == kept
    assert [m.decision for m in page.compare.members()].count("keep") == 1
    assert page.tally is not None and page.tally.files == COPIES - 1
    press(qtbot, page, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert {m.decision for m in stored(qtbot, worker, group.id).members} == {None}


def test_the_last_file_not_to_be_removed_may_be_out_of_sight(
    qtbot: QtBot, page: ReviewPage, worker: LibraryWorker
) -> None:
    """Whether something is kept is judged by all files, not by those shown."""
    group = page.compare.group
    assert group is not None
    for _ in range(COPIES - 1):
        press(qtbot, page, Qt.Key.Key_R)
        press(qtbot, page, Qt.Key.Key_Right)
    assert page.message.text() == ""
    press(qtbot, page, Qt.Key.Key_R)
    assert "none would be kept" in page.message.text()
    choices = [m.decision for m in stored(qtbot, worker, group.id).members]
    assert choices.count("remove") == COPIES - 1


def test_a_small_group_is_shown_whole(qtbot: QtBot, page: ReviewPage) -> None:
    first = all_names(page)[0]
    press(qtbot, page, Qt.Key.Key_Down)
    assert sorted(current_names(page)) == ["a.jpg", "b.jpg"]
    assert not page.part.isVisible()
    press(qtbot, page, Qt.Key.Key_Up)
    assert page.part.isVisible() and current(page) == first
