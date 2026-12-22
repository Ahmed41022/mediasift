"""The history page, offscreen: the session list, details, and undo that never overwrites."""

from __future__ import annotations

import hashlib
import os
import sys
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from mediasift.api import EXACT, Library, SessionInfo
from mediasift.gui.common import human_size
from mediasift.gui.history import HistoryPage
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.media.tree import Expected, build_tree

WHEN = datetime(2024, 1, 1, tzinfo=UTC)
Snapshot = dict[str, tuple[str, int]]


def snapshot(root: Path, *, skip_quarantine: bool = True) -> Snapshot:
    """Relative path, sha256 and mtime of every file under ``root``."""
    found: Snapshot = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if skip_quarantine and any("quarantine" in part.lower() for part in rel.parts):
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        found[rel.as_posix()] = (digest, path.stat().st_mtime_ns)
    return found


def contents(root: Path) -> Counter[str]:
    """Every file's hash, quarantine included: what must never be lost."""
    return Counter(
        hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file()
    )


class Removed:
    """What the fixture did before the window opened."""

    def __init__(self, before: Snapshot, after: Snapshot) -> None:
        self.before = before
        self.after = after

    @property
    def gone(self) -> list[str]:
        """Relative paths the removal took out of the tree."""
        return sorted(set(self.before) - set(self.after))


@pytest.fixture
def removed(library_dir: Path, tree: Expected) -> Removed:
    """A removal session made through the API, to the quarantine (never the trash)."""
    before = snapshot(tree.root)
    with Library.open(library_dir) as library:
        library.suggest(EXACT)
        library.apply(EXACT, backend="quarantine")
    return Removed(before, snapshot(tree.root))


@pytest.fixture
def page(qtbot: QtBot, removed: Removed, worker: LibraryWorker) -> Iterator[HistoryPage]:
    """The history page on a worker started after the removal, listing it."""
    made = HistoryPage(worker)
    qtbot.addWidget(made)
    made.show()
    made.refresh()
    qtbot.waitUntil(lambda: len(made.sessions) == 1, timeout=WAIT_MS)
    yield made


@pytest.fixture(scope="module")
def shared(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Expected, Removed]:
    """One removal for the tests that only look or say no, built once for the module."""
    base = tmp_path_factory.mktemp("history")
    tree = build_tree(base / "media")
    folder = base / "lib"
    before = snapshot(tree.root)
    with Library.open(folder) as library:
        library.add_root(tree.root)
        library.scan()
        library.find_exact()
        library.suggest(EXACT)
        library.apply(EXACT, backend="quarantine")
    return folder, tree, Removed(before, snapshot(tree.root))


@pytest.fixture
def looking(
    qtbot: QtBot, shared: tuple[Path, Expected, Removed]
) -> Iterator[tuple[HistoryPage, Removed, Expected]]:
    """The history page on the shared removal. Tests using it must change nothing."""
    folder, tree, removed = shared
    worker = LibraryWorker.for_path(folder)
    with qtbot.waitSignal(worker.opened, timeout=WAIT_MS):
        worker.start()
    made = HistoryPage(worker)
    qtbot.addWidget(made)
    made.show()
    made.refresh()
    qtbot.waitUntil(lambda: len(made.sessions) == 1, timeout=WAIT_MS)
    yield made, removed, tree
    assert worker.close()


def run_undo(qtbot: QtBot, page: HistoryPage, sessions: int = 2) -> None:
    """Click Undo and wait until the list shows the undo session."""
    with qtbot.waitSignal(page.worker.job_finished, timeout=WAIT_MS):
        qtbot.mouseClick(page.undo_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: len(page.sessions) == sessions, timeout=WAIT_MS)


def test_the_removal_is_listed_with_readable_values(
    looking: tuple[HistoryPage, Removed, Expected],
) -> None:
    page, _removed, tree = looking
    assert page.table.rowCount() == 1
    cells = [page.table.item(0, column).text() for column in range(page.table.columnCount())]  # type: ignore[union-attr]
    assert cells[0] == "1"
    assert cells[1] == "Removal to the quarantine folder"
    assert cells[2] == "Done"
    assert cells[4].isdigit() and int(cells[4]) > 0
    assert cells[5] == human_size(tree.reclaimable_bytes)
    assert cells[6] == "0"
    assert not page.empty_label.isVisibleTo(page)


def test_the_details_show_the_summary(looking: tuple[HistoryPage, Removed, Expected]) -> None:
    page, removed, tree = looking
    text = page.details.toPlainText()
    assert "Session 1: Removal to the quarantine folder" in text
    assert "State: Done" in text
    assert f"Files moved: {len(removed.gone)}" in text
    assert f"Space freed: {human_size(tree.reclaimable_bytes)}" in text
    assert "No problems." in text
    assert page.table.item(0, 4).text() == str(len(removed.gone))  # type: ignore[union-attr]


def test_undo_restores_the_tree_exactly(
    qtbot: QtBot, page: HistoryPage, removed: Removed, tree: Expected
) -> None:
    asked: list[str] = []

    def yes(_parent: QWidget, text: str) -> bool:
        asked.append(text)
        return True

    page.confirm = yes
    assert page.undo_button.isEnabled()
    run_undo(qtbot, page)

    assert len(asked) == 1
    assert f"{len(removed.gone)} file(s) of session 1" in asked[0]
    assert "the quarantine folder" in asked[0]
    assert snapshot(tree.root) == removed.before
    kinds = {s.id: (s.kind, s.state) for s in page.sessions}
    assert kinds == {2: ("undo", "done"), 1: ("remove", "undone")}
    assert page.table.item(0, 1).text() == "Undo of session 1"  # type: ignore[union-attr]
    assert page.table.item(1, 2).text() == "Undone"  # type: ignore[union-attr]
    assert not page.undo_button.isEnabled()  # the undo session is selected
    assert "cannot be undone" in page.undo_button.toolTip()
    assert f"Restored {len(removed.gone)} of {len(removed.gone)} files of session 1." in (
        page.details.toPlainText()
    )
    page.table.selectRow(1)
    assert not page.undo_button.isEnabled()
    assert "undone already" in page.undo_button.toolTip()


def test_declining_changes_nothing(
    qtbot: QtBot, looking: tuple[HistoryPage, Removed, Expected]
) -> None:
    page, removed, tree = looking
    root = tree.root
    everything = snapshot(root, skip_quarantine=False)
    asked: list[str] = []

    def no(_parent: QWidget, text: str) -> bool:
        asked.append(text)
        return False

    page.confirm = no
    qtbot.mouseClick(page.undo_button, Qt.MouseButton.LeftButton)
    qtbot.wait(50)
    assert len(asked) == 1
    assert snapshot(root, skip_quarantine=False) == everything
    assert snapshot(root) == removed.after
    assert len(page.sessions) == 1 and not page.worker.busy


def test_a_taken_place_is_never_overwritten(
    qtbot: QtBot, page: HistoryPage, removed: Removed, tree: Expected
) -> None:
    root = tree.root
    taken = root / removed.gone[0]
    taken.parent.mkdir(parents=True, exist_ok=True)
    taken.write_bytes(b"a new file that must survive")
    page.confirm = lambda _parent, _text: True
    run_undo(qtbot, page)

    assert taken.read_bytes() == b"a new file that must survive"
    restored = sorted(p for p in taken.parent.glob(f"{taken.stem} (restored *){taken.suffix}"))
    assert len(restored) == 1
    assert (
        hashlib.sha256(restored[0].read_bytes()).hexdigest() == removed.before[removed.gone[0]][0]
    )
    text = page.details.toPlainText()
    assert f"Came back beside the file now at its place, as {restored[0]}" in text
    others = {
        k: v
        for k, v in snapshot(root).items()
        if k not in (removed.gone[0], _rel(root, restored[0]))
    }
    assert others == {k: v for k, v in removed.before.items() if k != removed.gone[0]}


def _rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="a read-only folder only stops creating files on POSIX and not for root; "
    "Windows ignores the read-only flag of folders",
)
def test_a_read_only_target_reports_the_problem_and_loses_nothing(
    qtbot: QtBot, page: HistoryPage, removed: Removed, tree: Expected
) -> None:
    root = tree.root
    kept = Counter(digest for digest, _mtime in removed.before.values())
    folders = {(root / rel).parent for rel in removed.gone}
    for folder in folders:
        folder.chmod(0o500)
    try:
        page.confirm = lambda _parent, _text: True
        run_undo(qtbot, page)
        details = page.details.toPlainText()
        assert "Problems:" in details and "No problems." not in details
        assert f"Restored 0 of {len(removed.gone)} files of session 1." in details
        # every file, wherever it is now, is still there; the quarantine's own
        # bookkeeping files are not media and are left out of the comparison
        assert not kept - contents(root)
        assert {s.id: s.state for s in page.sessions}[1] == "done"
    finally:
        for folder in folders:
            folder.chmod(0o700)


def test_the_button_waits_for_running_jobs(
    qtbot: QtBot, looking: tuple[HistoryPage, Removed, Expected]
) -> None:
    page, _removed, _tree = looking
    assert page.undo_button.isEnabled()
    gate = _Gate()
    page.worker.submit("hold", lambda _library, _job: gate.wait(), quiet=False)
    qtbot.waitUntil(lambda: not page.undo_button.isEnabled(), timeout=WAIT_MS)
    assert "running job" in page.undo_button.toolTip()
    gate.open()
    qtbot.waitUntil(lambda: page.undo_button.isEnabled(), timeout=WAIT_MS)


class _Gate:
    """Holds the worker thread until the test lets go."""

    def __init__(self) -> None:
        import threading

        self._event = threading.Event()

    def wait(self) -> None:
        self._event.wait(WAIT_MS / 1000)

    def open(self) -> None:
        self._event.set()


def test_browsing_and_refreshing_never_change_files(
    qtbot: QtBot, looking: tuple[HistoryPage, Removed, Expected]
) -> None:
    page, _removed, tree = looking
    root = tree.root
    everything = snapshot(root, skip_quarantine=False)
    for _ in range(3):
        with qtbot.waitSignal(page.refreshed, timeout=WAIT_MS):
            page.refresh()
        page.table.selectRow(0)
    qtbot.wait(50)
    assert snapshot(root, skip_quarantine=False) == everything
    assert len(page.sessions) == 1


def _sessions(*numbers: int) -> tuple[SessionInfo, ...]:
    """Removals as the library lists them, the newest first."""
    return tuple(
        SessionInfo(n, "remove", "done", WHEN, WHEN, {"counts": {"done": n}})
        for n in sorted(numbers, reverse=True)
    )


def test_a_new_session_is_selected_whatever_was_selected_before(
    looking: tuple[HistoryPage, Removed, Expected],
) -> None:
    """Undo must be for what was done last, not for the older session of the row before."""
    page = looking[0]
    page._show(_sessions(1, 2, 3))
    page.table.selectRow(2)
    selected = page.selected_session()
    assert selected is not None and selected.id == 1
    page._show(_sessions(1, 2, 3, 4))
    selected = page.selected_session()
    assert selected is not None and selected.id == 4 and page.table.currentRow() == 0
    assert page.undo_button.isEnabled() and "Session 4" in page.details.toPlainText()


def test_a_refresh_without_a_new_session_keeps_the_chosen_row(
    looking: tuple[HistoryPage, Removed, Expected],
) -> None:
    page = looking[0]
    page._show(_sessions(1, 2, 3))
    page.table.selectRow(1)
    page._show(_sessions(1, 2, 3))
    selected = page.selected_session()
    assert selected is not None and selected.id == 2


def test_a_failed_undo_is_told_even_when_there_is_a_newer_session(
    looking: tuple[HistoryPage, Removed, Expected], monkeypatch: pytest.MonkeyPatch
) -> None:
    page = looking[0]
    page._show(_sessions(1, 2))
    monkeypatch.setattr(page, "refresh", lambda: page._show(_sessions(1, 2, 3)))
    page._undo_failed(1, OSError("the disk is gone"))
    selected = page.selected_session()
    assert selected is not None and selected.id == 1
    assert "the disk is gone" in page.details.toPlainText()


def test_nothing_removed_yet_shows_the_empty_state(qtbot: QtBot, worker: LibraryWorker) -> None:
    made = HistoryPage(worker)
    qtbot.addWidget(made)
    made.show()
    with qtbot.waitSignal(made.refreshed, timeout=WAIT_MS):
        made.refresh()
    assert made.empty_label.isVisibleTo(made)
    assert made.empty_label.text() == "Nothing has been removed yet."
    assert made.table.rowCount() == 0 and not made.undo_button.isEnabled()
    assert made.details.toPlainText() == ""
