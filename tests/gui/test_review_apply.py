"""Suggesting and applying from the review page: nothing is lost, everything can be undone."""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from mediasift.api import BACKENDS, BURST, EXACT, ApplyInfo, JobContext
from mediasift.gui.common import find_button_text, human_size
from mediasift.gui.overview import OverviewPage
from mediasift.gui.review import ReviewPage, Tally
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.gui.review_support import (
    ask,
    build_pictures,
    contents,
    make_page,
    open_worker,
    press,
    snapshot,
)
from tests.media.tree import Expected

LEFT = Qt.MouseButton.LeftButton


def marked(qtbot: QtBot, worker: LibraryWorker) -> list[Path]:
    """The files decided "remove", read through the API."""
    found = ask(
        qtbot,
        worker,
        lambda library: [
            m.path for g in library.iter_groups(EXACT) for m in g.members if m.decision == "remove"
        ],
    )
    return sorted(found)


@pytest.fixture
def suggested(qtbot: QtBot, worker: LibraryWorker) -> ReviewPage:
    """A page on a library whose exact groups all have suggestions."""
    ask(qtbot, worker, lambda library: library.suggest(EXACT))
    return make_page(qtbot, worker)


def preview(qtbot: QtBot, page: ReviewPage) -> None:
    """Open the apply panel and wait for the dry run."""
    qtbot.mouseClick(page.apply_button, LEFT)
    qtbot.waitUntil(lambda: page.confirm_button.isEnabled(), timeout=WAIT_MS)


def confirm_with(page: ReviewPage, answer: bool) -> list[str]:
    asked: list[str] = []

    def reply(_parent: QWidget, text: str) -> bool:
        asked.append(text)
        return answer

    page.confirm = reply
    return asked


def apply_now(qtbot: QtBot, page: ReviewPage) -> ApplyInfo:
    """Confirm with yes and wait for the finished apply."""
    confirm_with(page, True)
    with qtbot.waitSignal(page.applied, timeout=WAIT_MS) as signal:
        qtbot.mouseClick(page.confirm_button, LEFT)
    info = signal.args[0]
    assert isinstance(info, ApplyInfo)
    return info


def history_size(qtbot: QtBot, worker: LibraryWorker) -> int:
    return len(ask(qtbot, worker, lambda library: library.history()))


# --- suggest and the summary ---


def test_the_summary_says_how_far_the_decisions_go(
    qtbot: QtBot, worker: LibraryWorker, tree: Expected
) -> None:
    page = make_page(qtbot, worker)
    assert page.summary.text() == "0 groups decided, 0 files to remove, 0 B to free"
    assert not page.apply_button.isEnabled()  # nothing is marked remove
    qtbot.mouseClick(page.suggest_button, LEFT)
    qtbot.waitUntil(lambda: page.tally is not None and page.tally.files > 0, timeout=WAIT_MS)
    files = sum(len(g.paths) - 1 for g in tree.duplicate_groups)
    expected = f"5 groups decided, {files} files to remove, {human_size(tree.reclaimable_bytes)}"
    assert page.summary.text() == f"{expected} to free"
    assert "Suggestions made for 5 groups" in page.message.text()
    assert page.apply_button.isEnabled()
    # the list shows the suggestions without a key press
    first = page.groups.model.group_at(0)
    assert first is not None and any(m.decision == "remove" for m in first.members)


def test_the_summary_follows_each_decision_and_matches_a_fresh_read(
    qtbot: QtBot, suggested: ReviewPage
) -> None:
    before = suggested.tally
    assert before is not None
    press(qtbot, suggested, Qt.Key.Key_R)  # one more file to remove, or nothing new
    press(qtbot, suggested, Qt.Key.Key_U)
    press(qtbot, suggested, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    shown = suggested.tally
    suggested.refresh()
    qtbot.waitUntil(
        lambda: suggested.tally is not None and suggested.tally == shown, timeout=WAIT_MS
    )


def test_suggesting_for_bursts_marks_nothing(qtbot: QtBot, tmp_path: Path) -> None:
    worker = open_worker(build_pictures(tmp_path, bursts=True))
    try:
        page = make_page(qtbot, worker, BURST)
        qtbot.mouseClick(page.suggest_button, LEFT)
        qtbot.waitUntil(lambda: "Suggestions made" in page.message.text(), timeout=WAIT_MS)
        qtbot.waitUntil(lambda: page.tally is not None, timeout=WAIT_MS)
        assert page.tally is not None and page.tally.files == 0
        assert not page.apply_button.isEnabled()
        group = page.compare.group
        assert group is not None and all(m.decision != "remove" for m in group.members)
    finally:
        assert worker.close()


def test_suggest_and_apply_are_off_while_a_job_runs(qtbot: QtBot, suggested: ReviewPage) -> None:
    gate = threading.Event()
    started = threading.Event()

    def hold(_library: object, _job: JobContext) -> None:
        started.set()
        gate.wait(WAIT_MS / 1000)

    assert suggested.apply_button.isEnabled() and suggested.suggest_button.isEnabled()
    suggested.worker.submit("a long job", hold, quiet=False)
    qtbot.waitUntil(started.is_set, timeout=WAIT_MS)
    assert not suggested.apply_button.isEnabled() and not suggested.suggest_button.isEnabled()
    qtbot.mouseClick(suggested.apply_button, LEFT)
    assert suggested._stack.currentIndex() == 0  # nothing opened
    gate.set()
    qtbot.waitUntil(lambda: suggested.apply_button.isEnabled(), timeout=WAIT_MS)
    assert suggested.suggest_button.isEnabled()


# --- the preview ---


def test_the_preview_changes_nothing_and_shows_the_plan(
    qtbot: QtBot, suggested: ReviewPage, worker: LibraryWorker, tree: Expected
) -> None:
    before = snapshot(tree.root)
    decisions_before = ask(qtbot, worker, lambda library: list(library.iter_groups(EXACT)))
    preview(qtbot, suggested)
    assert suggested._stack.currentWidget() is suggested.panel
    text = suggested.preview.toPlainText()
    for path in marked(qtbot, worker):
        assert str(path) in text
    assert "quarantine" in text and "quarantine folder" in suggested.plan_label.text()
    files = sum(len(g.paths) - 1 for g in tree.duplicate_groups)
    assert suggested.plan_label.text() == (
        f"{files} files in 5 groups would move to the quarantine folder, "
        f"freeing {human_size(tree.reclaimable_bytes)}."
    )
    assert suggested.quarantine_radio.isChecked()
    assert snapshot(tree.root) == before
    assert history_size(qtbot, worker) == 0
    assert ask(qtbot, worker, lambda library: list(library.iter_groups(EXACT))) == decisions_before
    suggested.close_panel()
    assert suggested._stack.currentIndex() == 0 and snapshot(tree.root) == before


def test_the_preview_lists_what_is_left_alone(
    qtbot: QtBot, suggested: ReviewPage, worker: LibraryWorker
) -> None:
    # Every file of one group marked remove: the plan keeps the group out and says why.
    group = ask(qtbot, worker, lambda library: next(library.iter_groups(EXACT)))
    everything = {m.file_id: "remove" for m in group.members}
    ask(qtbot, worker, lambda library: library.decide_many(group.id, everything))
    suggested.refresh()
    qtbot.waitUntil(lambda: suggested.tally is not None, timeout=WAIT_MS)
    preview(qtbot, suggested)
    text = suggested.preview.toPlainText()
    assert "1 group is left alone" in text and "Warnings:" in text
    assert all(str(m.path) not in text.split("Warnings:")[0] for m in group.members)


def test_keys_do_not_decide_while_the_panel_is_open(qtbot: QtBot, suggested: ReviewPage) -> None:
    group = suggested.compare.group
    assert group is not None
    preview(qtbot, suggested)
    qtbot.keyClick(suggested.preview, Qt.Key.Key_K)
    qtbot.keyClick(suggested.panel, Qt.Key.Key_R)
    assert suggested.idle and not suggested.can_undo
    suggested.close_panel()
    assert suggested.compare.group == group


def test_another_place_plans_again(qtbot: QtBot, suggested: ReviewPage) -> None:
    preview(qtbot, suggested)
    assert suggested.backend == "quarantine"
    suggested.trash_radio.setChecked(True)  # only looked at: never confirmed in a test
    assert suggested.backend == "trash"
    qtbot.waitUntil(
        lambda: (
            "Recycle Bin" in suggested.plan_label.text() or "Trash" in suggested.plan_label.text()
        ),
        timeout=WAIT_MS,
    )
    assert "quarantine folder" not in suggested.plan_label.text()
    assert suggested._plan is not None and suggested._plan.backend != "quarantine"
    # Applying passes the choice the library takes, not the plan's name for the bin
    # ("recycle_bin" on Windows), which the library would refuse.
    assert suggested.planned_backend == "trash" and suggested.planned_backend in BACKENDS


def test_apply_is_off_while_nothing_is_marked(qtbot: QtBot, worker: LibraryWorker) -> None:
    page = make_page(qtbot, worker)
    qtbot.mouseClick(page.apply_button, LEFT)
    assert page._stack.currentIndex() == 0 and not page.apply_button.isEnabled()
    page.open_preview()  # not even by calling it
    assert page._stack.currentIndex() == 0


# --- saying no ---


def test_answering_no_changes_nothing(
    qtbot: QtBot, suggested: ReviewPage, worker: LibraryWorker, tree: Expected
) -> None:
    before = snapshot(tree.root)
    preview(qtbot, suggested)
    asked = confirm_with(suggested, False)
    with qtbot.assertNotEmitted(worker.job_started, wait=150):
        qtbot.mouseClick(suggested.confirm_button, LEFT)
    assert len(asked) == 1 and "quarantine folder" in asked[0] and "History" in asked[0]
    assert snapshot(tree.root) == before
    assert history_size(qtbot, worker) == 0
    assert suggested._stack.currentWidget() is suggested.panel  # still there to think again
    assert suggested.confirm_button.isEnabled()


# --- applying ---


def test_apply_moves_exactly_the_marked_files_and_undo_brings_them_back(
    qtbot: QtBot, suggested: ReviewPage, worker: LibraryWorker, tree: Expected
) -> None:
    before = snapshot(tree.root)
    every_file = contents(tree.root)
    to_remove = marked(qtbot, worker)
    preview(qtbot, suggested)
    info = apply_now(qtbot, suggested)

    assert sorted(r.path for r in info.results if r.state == "done") == to_remove
    assert info.count("done") == len(to_remove) == len(info.results)
    after = snapshot(tree.root)
    gone = set(before) - set(after)
    assert {tree.root / p for p in gone} == set(to_remove)
    assert set(after) == set(before) - gone
    assert all(after[p] == before[p] for p in after)  # nothing else was touched
    stored = [r.stored for r in info.results]
    assert all(s is not None and s.is_file() and ".mediasift-quarantine" in s.parts for s in stored)
    assert not every_file - contents(tree.root)  # no content lost (the quarantine is in it)

    text = suggested.result.toPlainText()
    assert f"Moved {len(to_remove)} files" in text and human_size(info.bytes_freed) in text
    assert f"session {info.session_id}" in text and "History" in text
    assert suggested.result.isVisibleTo(suggested) and not suggested.confirm_button.isVisibleTo(
        suggested
    )
    assert suggested.panel_title.text() == "Result"
    suggested.close_panel()
    qtbot.waitUntil(lambda: suggested.tally is not None, timeout=WAIT_MS)  # the list reloaded

    ask(qtbot, worker, lambda library: library.undo())
    assert snapshot(tree.root) == before


def test_a_changed_and_a_read_only_file_are_skipped_and_the_page_says_why(
    qtbot: QtBot, suggested: ReviewPage, worker: LibraryWorker, tree: Expected
) -> None:
    to_remove = marked(qtbot, worker)
    changed, locked, moving = to_remove[0], to_remove[1], to_remove[2:]
    preview(qtbot, suggested)
    changed.write_bytes(changed.read_bytes() + b" edited afterwards")  # after the preview
    edited = changed.read_bytes()
    os.chmod(locked, 0o444)
    before = snapshot(tree.root)
    try:
        info = apply_now(qtbot, suggested)
        skipped = {r.path: r for r in info.results if r.state == "skipped"}
        assert set(skipped) == {changed, locked}
        assert skipped[changed].code in ("changed", "content_changed")
        assert skipped[locked].code == "file_read_only"
        assert info.count("done") == len(moving)
        assert changed.read_bytes() == edited and locked.is_file()  # nothing lost
        after = snapshot(tree.root)
        assert set(before) - set(after) == {p.relative_to(tree.root).as_posix() for p in moving}
        text = suggested.result.toPlainText()
        assert "2 files were left where they are" in text
        for path, result in skipped.items():
            assert str(path) in text and result.message in text
        assert "read-only" in text and "changed" in text
    finally:
        os.chmod(locked, 0o644)


@pytest.mark.skipif(sys.platform == "win32", reason="folder permissions are POSIX")
def test_a_read_only_folder_is_skipped_and_reported(
    qtbot: QtBot, suggested: ReviewPage, worker: LibraryWorker
) -> None:
    to_remove = marked(qtbot, worker)
    folder = to_remove[0].parent
    preview(qtbot, suggested)
    os.chmod(folder, 0o555)
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("running as a user who may write anywhere")
        info = apply_now(qtbot, suggested)
        stuck = {r.path for r in info.results if r.state == "skipped"}
        assert stuck and all(p.parent == folder for p in stuck)
        assert all(p.is_file() for p in stuck)
        assert all(str(p) in suggested.result.toPlainText() for p in stuck)
    finally:
        os.chmod(folder, 0o755)


# --- where the page goes on afterwards ---


def group_ids(page: ReviewPage) -> list[int]:
    groups = map(page.groups.model.group_at, range(page.groups.model.rowCount()))
    return [group.id for group in groups if group is not None]


def test_after_an_apply_the_page_goes_on_with_the_next_open_group(
    qtbot: QtBot, worker: LibraryWorker
) -> None:
    page = make_page(qtbot, worker)
    worker.changed.connect(page.refresh)  # as the main window does after every job
    first, second, third, fourth, last = group_ids(page)
    press(qtbot, page, Qt.Key.Key_Down)
    press(qtbot, page, Qt.Key.Key_K)
    press(qtbot, page, Qt.Key.Key_Down)
    press(qtbot, page, Qt.Key.Key_K)
    assert page.compare.group is not None and page.compare.group.id == third
    assert second not in (first, third)
    preview(qtbot, page)
    apply_now(qtbot, page)
    qtbot.waitUntil(lambda: page.groups.current_group() is not None, timeout=WAIT_MS)
    qtbot.waitUntil(lambda: page.tally is not None and page.idle, timeout=WAIT_MS)
    qtbot.waitUntil(lambda: not page.groups.model.loading, timeout=WAIT_MS)
    assert group_ids(page) == [first, fourth, last]  # the two that are done are not listed
    current = page.groups.current_group()
    assert current is not None and current.id == fourth  # not back to the first
    assert page.compare.group is not None and page.compare.group.id == fourth
    assert page.tally == Tally()


def test_a_page_whose_groups_are_done_says_so(
    qtbot: QtBot, suggested: ReviewPage, worker: LibraryWorker
) -> None:
    preview(qtbot, suggested)
    apply_now(qtbot, suggested)
    groups = suggested.groups
    qtbot.waitUntil(lambda: groups.empty.isVisibleTo(groups), timeout=WAIT_MS)
    assert groups.empty.text().startswith("Nothing left here")
    assert find_button_text(EXACT) in groups.empty.text()
    assert groups.header.text().startswith("0 groups")
    assert suggested.compare.group is None and not suggested.can_undo
    overview = OverviewPage(worker)
    qtbot.addWidget(overview)
    overview.refresh()
    qtbot.waitUntil(lambda: overview.snapshot is not None, timeout=WAIT_MS)
    assert overview.kind_labels[EXACT].text() == "nothing left; a new search may find more"
    assert overview.kind_labels[BURST].text() == "not searched yet"

    ask(qtbot, worker, lambda library: library.undo())
    suggested.refresh()
    qtbot.waitUntil(lambda: groups.model.rowCount() == 5, timeout=WAIT_MS)
    qtbot.waitUntil(lambda: groups.list.isVisibleTo(groups), timeout=WAIT_MS)
    overview.refresh()
    qtbot.waitUntil(lambda: "5 groups" in overview.kind_labels[EXACT].text(), timeout=WAIT_MS)
