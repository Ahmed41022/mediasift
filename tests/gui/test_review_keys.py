"""Reviewing by keyboard: every key, stored decisions, undo and redo, refusals, paging."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLineEdit
from pytestqt.qtbot import QtBot

from mediasift.api import BURST, EXACT, GroupInfo
from mediasift.core.types import FileStatus
from mediasift.db.files import FilesRepo
from mediasift.gui.review import ReviewPage
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.gui.review_support import (
    ask,
    build_pictures,
    current_names,
    decisions,
    make_page,
    open_worker,
    press,
    stored,
)

K, R, U = Qt.Key.Key_K, Qt.Key.Key_R, Qt.Key.Key_U
SHIFT, CTRL = Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.ControlModifier


@pytest.fixture(scope="module")
def shared_library(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One library for the tests that only look: built once for this module."""
    from mediasift.api import Library
    from tests.media.tree import build_tree

    base = tmp_path_factory.mktemp("review_keys")
    tree = build_tree(base / "media")
    folder = base / "lib"
    with Library.open(folder) as library:
        library.add_root(tree.root)
        library.scan()
        library.find_exact()
    return folder


@pytest.fixture
def reader(qtbot: QtBot, shared_library: Path) -> Iterator[LibraryWorker]:
    made = open_worker(shared_library)
    yield made
    assert made.close()


def group_of(page: ReviewPage) -> GroupInfo:
    assert page.compare.group is not None
    return page.compare.group


# --- the hint, the tooltips and moving about (nothing is decided) ---


def test_the_keys_are_shown_in_a_hint_and_in_tooltips(qtbot: QtBot, reader: LibraryWorker) -> None:
    page = make_page(qtbot, reader)
    for text in ("Left/Right", "K ", "Shift+K", "R ", "U ", "Space", "Ctrl+Z", "Ctrl+Y"):
        assert text in page.hint.text()
    assert page.hint.isVisibleTo(page)
    tips = {name: button.toolTip() for name, button in page.buttons.items()}
    assert "(K)" in tips["reviewKeep"] and "(Shift+K)" in tips["reviewKeepThis"]
    assert "(R)" in tips["reviewRemove"] and "(U)" in tips["reviewUndecided"]
    assert "Ctrl+Z" in tips["reviewUndo"] and "Ctrl+Y" in tips["reviewRedo"]
    assert "Space" in page.groups.list.toolTip() and "Left" in page.compare.toolTip()


def test_left_and_right_move_between_the_files(qtbot: QtBot, reader: LibraryWorker) -> None:
    page = make_page(qtbot, reader)
    count = len(group_of(page).members)
    assert count >= 2 and page.compare.current_index == 0
    press(qtbot, page, Qt.Key.Key_Right)
    assert page.compare.current_index == 1
    press(qtbot, page, Qt.Key.Key_Left)
    press(qtbot, page, Qt.Key.Key_Left)  # stops at the first
    assert page.compare.current_index == 0
    for _ in range(count + 2):
        press(qtbot, page, Qt.Key.Key_Right)
    assert page.compare.current_index == count - 1  # and at the last
    assert page.compare.panes[count - 1].is_current


def test_right_and_left_follow_a_right_to_left_layout(qtbot: QtBot, reader: LibraryWorker) -> None:
    page = make_page(qtbot, reader)
    page.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    press(qtbot, page, Qt.Key.Key_Left)  # to the left is forward now
    assert page.compare.current_index == 1
    press(qtbot, page, Qt.Key.Key_Right)  # and Right goes back
    assert page.compare.current_index == 0
    press(qtbot, page, Qt.Key.Key_Right)
    assert page.compare.current_index == 0


def test_keys_work_with_the_focus_on_any_child(qtbot: QtBot, reader: LibraryWorker) -> None:
    page = make_page(qtbot, reader)
    for target in (page.compare, page.compare.scroll_area, page.groups.list, page.suggest_button):
        page.compare.set_current(0)
        target.setFocus()
        qtbot.keyClick(target, Qt.Key.Key_Right)
        assert page.compare.current_index == 1, target.objectName()


def test_group_keys_move_one_group_each(qtbot: QtBot, reader: LibraryWorker) -> None:
    page = make_page(qtbot, reader)
    model = page.groups.model
    assert model.rowCount() == 5
    first = page.groups.current_group()
    press(qtbot, page, Qt.Key.Key_Down)
    assert page.groups.current_group() is model.group_at(1)  # one step: not handled twice
    press(qtbot, page, Qt.Key.Key_J)
    assert page.groups.current_group() is model.group_at(2)
    press(qtbot, page, Qt.Key.Key_Space)
    assert page.groups.current_group() is model.group_at(3)
    press(qtbot, page, Qt.Key.Key_Up)
    assert page.groups.current_group() is model.group_at(2)
    press(qtbot, page, Qt.Key.Key_F)
    press(qtbot, page, Qt.Key.Key_F)
    assert page.groups.current_group() is first
    press(qtbot, page, Qt.Key.Key_F)
    assert "first group" in page.message.text()
    assert page.compare.group is first  # the comparison follows the selection


def test_next_group_goes_on_past_the_first_page_and_stops_at_the_end(
    qtbot: QtBot, reader: LibraryWorker
) -> None:
    page = make_page(qtbot, reader, page_size=2, list_height=60)
    assert page.groups.model.rowCount() == 2 and page.groups.model.has_more
    seen = [group_of(page).id]
    for _ in range(4):
        press(qtbot, page, Qt.Key.Key_Down)
        qtbot.waitUntil(lambda: group_of(page).id != seen[-1], timeout=WAIT_MS)
        seen.append(group_of(page).id)
    assert len(set(seen)) == 5 and page.groups.model.rowCount() == 5
    assert page.groups.current_group() is page.groups.model.group_at(4)
    press(qtbot, page, Qt.Key.Key_Down)
    assert "last group" in page.message.text() and group_of(page).id == seen[-1]


def test_typing_in_a_text_field_is_not_taken(qtbot: QtBot, reader: LibraryWorker) -> None:
    page = make_page(qtbot, reader)
    field = QLineEdit(page)
    page.layout().addWidget(field)  # type: ignore[union-attr]
    page._watch_keys()  # the page looks at the keys of every child, this one too
    field.show()
    field.setFocus()
    assert QApplication.focusWidget() is field
    before = group_of(page)
    for key in ("k", "r", "u", "j", " "):
        qtbot.keyClicks(field, key)
    assert field.text() == "kruj "
    assert page.idle and group_of(page) is before
    assert page.groups.current_group() is before


# --- deciding ---


@pytest.fixture
def fresh(qtbot: QtBot, worker: LibraryWorker) -> ReviewPage:
    return make_page(qtbot, worker)


def test_k_keeps_this_file_and_removes_the_others(
    qtbot: QtBot, fresh: ReviewPage, worker: LibraryWorker
) -> None:
    group = group_of(fresh)
    press(qtbot, fresh, Qt.Key.Key_Right)
    press(qtbot, fresh, K)
    now = stored(qtbot, worker, group.id)
    expected = {m.path.name: ("remove", "user") for m in group.members}
    expected[group.members[1].path.name] = ("keep", "user")
    assert decisions(now) == expected
    # the row and the badges show what the library returned, without a reload
    assert fresh.groups.model.group_at(0) == now and fresh.compare.group == now
    badges = [pane.badge.text() for pane in fresh.compare.panes]
    assert badges[1] == "✓ Keep (your choice)" and badges[0] == "✗ Remove (your choice)"
    assert fresh.compare.current_index == 1  # the view stayed where it was
    assert fresh.tally is not None and fresh.tally.files == len(group.members) - 1


def test_shift_k_keeps_this_file_and_leaves_the_others(
    qtbot: QtBot, fresh: ReviewPage, worker: LibraryWorker
) -> None:
    group = group_of(fresh)
    press(qtbot, fresh, K, SHIFT)
    now = decisions(stored(qtbot, worker, group.id))
    assert now[group.members[0].path.name] == ("keep", "user")
    assert all(now[m.path.name] == (None, None) for m in group.members[1:])


def test_r_marks_remove_and_u_goes_back_to_undecided(
    qtbot: QtBot, fresh: ReviewPage, worker: LibraryWorker
) -> None:
    group = group_of(fresh)
    press(qtbot, fresh, Qt.Key.Key_Right)
    press(qtbot, fresh, R)
    first, second = group.members[0].path.name, group.members[1].path.name
    now = decisions(stored(qtbot, worker, group.id))
    assert now[second] == ("remove", "user") and now[first] == (None, None)
    assert fresh.summary.text().startswith("1 group decided, 1 file to remove")
    press(qtbot, fresh, U)
    assert decisions(stored(qtbot, worker, group.id))[second] == ("undecided", "user")
    assert fresh.compare.panes[1].badge.text() == "? Undecided"
    assert fresh.summary.text().startswith("0 groups decided, 0 files to remove")


def test_deciding_the_next_group_after_moving_on(
    qtbot: QtBot, fresh: ReviewPage, worker: LibraryWorker
) -> None:
    first = group_of(fresh)
    press(qtbot, fresh, Qt.Key.Key_Down)
    second = group_of(fresh)
    press(qtbot, fresh, K)
    assert decisions(stored(qtbot, worker, first.id))[first.members[0].path.name] == (None, None)
    assert decisions(stored(qtbot, worker, second.id))[second.members[0].path.name][0] == "keep"
    assert fresh.groups.model.group_at(0) == first  # the first row did not change


def test_quick_keys_are_applied_in_order(
    qtbot: QtBot, fresh: ReviewPage, worker: LibraryWorker
) -> None:
    group = group_of(fresh)
    names = [m.path.name for m in group.members]
    for key, mods in ((K, Qt.KeyboardModifier.NoModifier), (U, Qt.KeyboardModifier.NoModifier)):
        press(qtbot, fresh, key, mods, wait=False)  # no waiting between presses
    press(qtbot, fresh, Qt.Key.Key_Z, CTRL, wait=False)
    qtbot.waitUntil(lambda: fresh.idle, timeout=WAIT_MS)
    now = decisions(stored(qtbot, worker, group.id))
    assert now[names[0]] == ("keep", "user")  # K, U, then Ctrl+Z took U back
    assert all(now[name] == ("remove", "user") for name in names[1:])


# --- undo and redo ---


def test_ctrl_z_restores_the_earlier_state_with_the_suggestions(
    qtbot: QtBot, worker: LibraryWorker
) -> None:
    ask(qtbot, worker, lambda library: library.suggest(EXACT))
    page = make_page(qtbot, worker)
    group = group_of(page)
    assert any(m.decided_by == "auto" for m in group.members)
    suggested = decisions(stored(qtbot, worker, group.id))
    press(qtbot, page, Qt.Key.Key_Right)
    press(qtbot, page, K)  # your choice replaces some of the suggestions
    after = decisions(stored(qtbot, worker, group.id))
    assert after != suggested and any(by == "user" for _, by in after.values())
    press(qtbot, page, Qt.Key.Key_Z, CTRL)
    assert decisions(stored(qtbot, worker, group.id)) == suggested  # reasons too
    assert stored(qtbot, worker, group.id) == group
    assert page.compare.group == group and page.groups.model.group_at(0) == group
    assert page.can_redo and not page.can_undo
    press(qtbot, page, Qt.Key.Key_Z, CTRL)  # nothing more to take back
    assert "Nothing to take back" in page.message.text()
    press(qtbot, page, Qt.Key.Key_Y, CTRL)
    assert decisions(stored(qtbot, worker, group.id)) == after
    press(qtbot, page, Qt.Key.Key_Z, CTRL)
    assert decisions(stored(qtbot, worker, group.id)) == suggested
    press(qtbot, page, Qt.Key.Key_Z, CTRL | SHIFT)
    assert decisions(stored(qtbot, worker, group.id)) == after
    assert page.can_undo and not page.can_redo


def test_a_new_decision_clears_what_could_be_done_again(
    qtbot: QtBot, fresh: ReviewPage, worker: LibraryWorker
) -> None:
    group = group_of(fresh)
    press(qtbot, fresh, K)
    press(qtbot, fresh, Qt.Key.Key_Z, CTRL)
    assert fresh.can_redo
    press(qtbot, fresh, R)
    assert not fresh.can_redo
    assert decisions(stored(qtbot, worker, group.id))[group.members[0].path.name][0] == "remove"


def test_undo_goes_back_to_the_group_that_was_decided(
    qtbot: QtBot, fresh: ReviewPage, worker: LibraryWorker
) -> None:
    first = group_of(fresh)
    press(qtbot, fresh, K)
    press(qtbot, fresh, Qt.Key.Key_Down)
    assert group_of(fresh).id != first.id
    press(qtbot, fresh, Qt.Key.Key_Z, CTRL)
    assert group_of(fresh).id == first.id  # you see what changed
    assert decisions(stored(qtbot, worker, first.id)) == decisions(first)


# --- the rule: something is always kept ---


def test_a_decision_that_keeps_nothing_is_refused_at_once(
    qtbot: QtBot, fresh: ReviewPage, worker: LibraryWorker
) -> None:
    group = group_of(fresh)
    count = len(group.members)
    for index in range(count - 1):
        fresh.compare.set_current(index)
        press(qtbot, fresh, R)
        assert fresh.message.text() == ""
    fresh.compare.set_current(count - 1)
    press(qtbot, fresh, R)  # the last one would leave nothing
    assert "none would be kept" in fresh.message.text()
    now = decisions(stored(qtbot, worker, group.id))
    assert now[group.members[-1].path.name] == (None, None)
    assert sum(1 for choice, _ in now.values() if choice == "remove") == count - 1
    # the refusal is not a decision: Ctrl+Z takes back the one before it
    press(qtbot, fresh, Qt.Key.Key_Z, CTRL)
    assert decisions(stored(qtbot, worker, group.id))[group.members[count - 2].path.name][0] is None


def test_the_refusal_also_holds_when_the_library_decides(
    qtbot: QtBot, fresh: ReviewPage, worker: LibraryWorker
) -> None:
    """The window checks what it shows, the work checks what is stored: both say no."""
    group = group_of(fresh)
    others = {m.file_id: "remove" for m in group.members[1:]}
    ask(qtbot, worker, lambda library: library.decide_many(group.id, others))
    assert group_of(fresh).members[0].decision is None  # the page still shows the old state
    press(qtbot, fresh, R)
    qtbot.waitUntil(lambda: "none would be kept" in fresh.message.text(), timeout=WAIT_MS)
    assert decisions(stored(qtbot, worker, group.id))[group.members[0].path.name] == (None, None)
    assert not fresh.can_undo


# --- burst groups: your decisions only ---


def test_bursts_take_your_decisions_and_nothing_is_marked_by_itself(
    qtbot: QtBot, tmp_path: Path
) -> None:
    worker = open_worker(build_pictures(tmp_path, bursts=True))
    try:
        page = make_page(qtbot, worker, BURST)
        group = group_of(page)
        assert len(group.members) == 3
        ask(qtbot, worker, lambda library: library.suggest(BURST))
        suggested = stored(qtbot, worker, group.id)
        assert all(m.decision != "remove" for m in suggested.members)  # never automatic
        assert all(m.decided_by != "user" for m in suggested.members)
        press(qtbot, page, Qt.Key.Key_Right)
        press(qtbot, page, K)  # your decision: this moment kept, the others to remove
        mine = decisions(stored(qtbot, worker, group.id))
        names = current_names(page)
        assert mine[names[1]] == ("keep", "user")
        assert mine[names[0]] == ("remove", "user") and mine[names[2]] == ("remove", "user")
        press(qtbot, page, Qt.Key.Key_Z, CTRL)
        assert all(m.decided_by != "user" for m in stored(qtbot, worker, group.id).members)
        press(qtbot, page, R)  # one file only: the others are left alone
        now = stored(qtbot, worker, group.id)
        assert decisions(now)[names[1]] == ("remove", "user")
        assert all(m.decision != "remove" for m in now.members if m.path.name != names[1])
    finally:
        assert worker.close()


def test_the_tally_counts_each_removed_file_at_its_own_size() -> None:
    from datetime import UTC, datetime
    from pathlib import Path

    from mediasift.api import SIMILAR, GroupInfo, MemberInfo
    from mediasift.gui.review import Tally, tally_of

    def member(file_id: int, size: int, decision: str, owner: int | None = None) -> MemberInfo:
        when = datetime.now(UTC)
        path = Path(f"{file_id}.jpg")
        return MemberInfo(file_id, path, size, when, "image", 1, owner, decision, "user")

    group = GroupInfo(
        7,
        SIMILAR,
        5000,
        0,
        (
            member(1, 5000, "keep"),
            member(2, 1000, "remove"),
            member(3, 300, "remove"),
            member(4, 300, "remove", owner=3),  # another name of 3 frees nothing
        ),
    )
    assert tally_of(group) == Tally(groups=1, files=3, size=1300)


# --- undo and redo when someone else decided since ---


def decide_elsewhere(
    qtbot: QtBot, worker: LibraryWorker, group: GroupInfo, index: int, choice: str
) -> GroupInfo:
    """A decision that does not come through this page, as a phone's."""
    file_id = group.members[index].file_id
    ask(qtbot, worker, lambda library: library.decide(group.id, file_id, choice))
    return stored(qtbot, worker, group.id)


@pytest.mark.parametrize("redo", [False, True], ids=["undo", "redo"])
def test_a_later_decision_of_someone_else_is_not_overwritten(
    qtbot: QtBot, fresh: ReviewPage, worker: LibraryWorker, redo: bool
) -> None:
    group = group_of(fresh)
    press(qtbot, fresh, K)
    if redo:
        press(qtbot, fresh, Qt.Key.Key_Z, CTRL)
    later = decide_elsewhere(qtbot, worker, group, 0, "undecided" if not redo else "remove")
    press(qtbot, fresh, Qt.Key.Key_Y if redo else Qt.Key.Key_Z, CTRL)
    assert stored(qtbot, worker, group.id) == later
    assert "changed since" in fresh.message.text()
    assert group_of(fresh) == later and fresh.groups.model.group_at(0) == later
    assert not fresh.can_undo and not fresh.can_redo  # the step is dropped, not kept in the way
    qtbot.waitUntil(lambda: fresh.tally is not None, timeout=WAIT_MS)
    removed = sum(member.decision == "remove" for member in later.members)
    assert fresh.tally is not None and fresh.tally.files == removed


def test_a_step_that_cannot_be_taken_does_not_block_the_one_before(
    qtbot: QtBot, fresh: ReviewPage, worker: LibraryWorker
) -> None:
    first = group_of(fresh)
    before = stored(qtbot, worker, first.id)
    press(qtbot, fresh, K)
    press(qtbot, fresh, Qt.Key.Key_Down)
    second = group_of(fresh)
    press(qtbot, fresh, K)
    later = decide_elsewhere(qtbot, worker, second, 0, "remove")
    press(qtbot, fresh, Qt.Key.Key_Z, CTRL)
    assert stored(qtbot, worker, second.id) == later and group_of(fresh).id == second.id
    press(qtbot, fresh, Qt.Key.Key_Z, CTRL)
    assert stored(qtbot, worker, first.id) == before and group_of(fresh).id == first.id
    assert fresh.can_redo and not fresh.can_undo


def set_status(
    qtbot: QtBot, worker: LibraryWorker, group: GroupInfo, status: FileStatus, count: int
) -> None:
    """What a scan does to files that are gone, or back."""
    ids = [m.file_id for m in group.members[:count]]
    ask(qtbot, worker, lambda library: FilesRepo(library._db).set_status(ids, status))


@pytest.mark.parametrize("key", [Qt.Key.Key_Z, Qt.Key.Key_K], ids=["undo", "decide"])
def test_nothing_changes_in_a_group_that_is_not_shown_any_more(
    qtbot: QtBot, fresh: ReviewPage, worker: LibraryWorker, key: Qt.Key
) -> None:
    """A scan found its files gone while the page still shows it."""
    group = group_of(fresh)
    press(qtbot, fresh, K)
    decided = stored(qtbot, worker, group.id)
    if key == Qt.Key.Key_K:
        press(qtbot, fresh, Qt.Key.Key_Right)
    set_status(qtbot, worker, group, FileStatus.MISSING, len(group.members) - 1)
    press(qtbot, fresh, key, CTRL if key == Qt.Key.Key_Z else Qt.KeyboardModifier.NoModifier)
    assert "not shown any more" in fresh.message.text()
    assert fresh.can_undo is (key == Qt.Key.Key_K)  # a step that cannot be taken is dropped
    assert not fresh.can_redo
    set_status(qtbot, worker, group, FileStatus.PRESENT, len(group.members) - 1)
    assert stored(qtbot, worker, group.id) == decided


def test_undo_changes_nothing_when_some_files_of_the_group_are_gone(
    qtbot: QtBot, fresh: ReviewPage, worker: LibraryWorker
) -> None:
    group = next(
        g
        for g in ask(qtbot, worker, lambda library: list(library.iter_groups("exact")))
        if len(g.members) > 2
    )
    assert fresh.groups.select_group(group.id)
    press(qtbot, fresh, K)
    decided = stored(qtbot, worker, group.id)
    set_status(qtbot, worker, group, FileStatus.MISSING, 1)
    press(qtbot, fresh, Qt.Key.Key_Z, CTRL)
    assert "changed since" in fresh.message.text() and not fresh.can_undo
    set_status(qtbot, worker, group, FileStatus.PRESENT, 1)
    assert stored(qtbot, worker, group.id) == decided
