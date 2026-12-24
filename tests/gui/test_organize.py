"""The Organize page, offscreen: template check, preview, confirm, organize, undo from History."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from mediasift.api import ORGANIZE_TEMPLATE, OrganizeInfo
from mediasift.gui import i18n
from mediasift.gui.history import HistoryPage
from mediasift.gui.i18n import ar, strip_isolates, tr
from mediasift.gui.main_window import ORGANIZE, MainWindow, use_language
from mediasift.gui.organize import OrganizePage
from mediasift.gui.organize.model import DESTINATION, NOTES, SOURCE
from mediasift.gui.organize.text import TEMPLATE_FIELDS
from mediasift.gui.worker import LibraryWorker
from tests.actions.move_kit import everything_below, files_below
from tests.gui.conftest import WAIT_MS
from tests.gui.rtl_support import latin_left, window_texts
from tests.media.tree import Expected

RTL = Qt.LayoutDirection.RightToLeft


class Asked:
    """A stand-in for the confirmation question: records what was asked, answers as told."""

    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.questions: list[str] = []

    def __call__(self, _parent: object, text: str) -> bool:
        self.questions.append(text)
        return self.answer


@pytest.fixture
def target(tree: Expected) -> Path:
    return tree.root / "Sorted"


@pytest.fixture
def page(qtbot: QtBot, worker: LibraryWorker, target: Path) -> Iterator[OrganizePage]:
    """The page with a folder already chosen. The question is answered "no" until a test says."""
    made = OrganizePage(worker)
    qtbot.addWidget(made)
    made.show()
    made.choose_folder = lambda _parent: str(target)
    made.confirm = Asked(False)
    qtbot.mouseClick(made.choose_button, Qt.MouseButton.LeftButton)
    yield made


def show_preview(qtbot: QtBot, page: OrganizePage) -> None:
    with qtbot.waitSignal(page.previewed, timeout=WAIT_MS):
        qtbot.mouseClick(page.preview_button, Qt.MouseButton.LeftButton)


def run_organize(qtbot: QtBot, page: OrganizePage) -> OrganizeInfo:
    with qtbot.waitSignal(page.organized, timeout=WAIT_MS) as done:
        qtbot.mouseClick(page.run_button, Qt.MouseButton.LeftButton)
    info = done.args[0]
    assert isinstance(info, OrganizeInfo)
    return info


def cell(page: OrganizePage, row: int, column: int) -> str:
    return str(page.model.index(row, column).data(Qt.ItemDataRole.DisplayRole))


# --- the template ---


def test_the_template_starts_as_the_default_and_the_buttons_follow_the_inputs(
    qtbot: QtBot, worker: LibraryWorker
) -> None:
    page = OrganizePage(worker)
    qtbot.addWidget(page)
    page.show()
    assert page.template == ORGANIZE_TEMPLATE
    assert not page.preview_button.isEnabled()  # no folder yet
    assert not page.run_button.isEnabled()  # nothing previewed
    page.choose_folder = lambda _parent: None  # the dialog was cancelled
    qtbot.mouseClick(page.choose_button, Qt.MouseButton.LeftButton)
    assert page.target == "" and not page.preview_button.isEnabled()
    page.target_edit.setText("somewhere")
    assert page.preview_button.isEnabled()


def test_a_bad_template_shows_the_parsers_message_and_blocks_the_preview(
    qtbot: QtBot, page: OrganizePage
) -> None:
    page.template_edit.setText("{nonsense}/{name}{ext}")
    qtbot.waitUntil(lambda: "nonsense" in page.template_status.text(), timeout=WAIT_MS)
    assert page.template_status.text().startswith(tr("The template cannot be used: ")[:20])
    assert not page.preview_button.isEnabled()

    page.use_default_template()
    qtbot.waitUntil(
        lambda: page.template_status.text() == tr("The template is valid."), timeout=WAIT_MS
    )
    assert page.preview_button.isEnabled()

    page.template_edit.setText("{year")  # unfinished
    qtbot.waitUntil(lambda: not page.preview_button.isEnabled(), timeout=WAIT_MS)
    assert page.template_status.text() != tr("The template is valid.")


# --- preview, confirm, organize ---


def test_preview_fills_the_table_and_changes_nothing(
    qtbot: QtBot, page: OrganizePage, tree: Expected, target: Path
) -> None:
    before = everything_below(tree.root)
    show_preview(qtbot, page)
    plan = page.plan
    assert plan is not None and plan.moves
    assert page.model.rowCount() == len(plan.moves)
    assert page.model.columnCount() == 5
    moved = {str(file.path): str(file.destination) for file in plan.moves}
    for row in range(page.model.rowCount()):
        assert moved[cell(page, row, SOURCE)] == cell(page, row, DESTINATION)
        assert cell(page, row, DESTINATION).startswith(str(target))
    assert page.summary.text() == tr(
        "Files to move: {count}; folders: {folders}; in place already: {in_place}; "
        "not moved: {refused}.",
        count=len(plan.moves),
        folders=len({str(Path(d).parent) for d in moved.values()}),
        in_place=0,
        refused=len(plan.refused),
    )
    assert page.run_button.isEnabled()
    assert everything_below(tree.root) == before
    assert not target.exists()


def test_a_note_says_it_in_words_for_a_date_the_name_contradicts(
    qtbot: QtBot, page: OrganizePage, tree: Expected
) -> None:
    show_preview(qtbot, page)
    assert page.plan is not None
    # Files modified in the same second get the same name from the default template: the
    # library numbers them and says so, and the page puts that in words.
    notes = [cell(page, row, NOTES) for row in range(page.model.rowCount())]
    assert any(note.startswith(tr("Name changed: {detail}", detail="")[:13]) for note in notes)
    conflicted = replace(
        page.plan.moves[0],
        date_conflict="the file name says 2020-01-01 (YYYYMMDD)",
        changes=("the name was normalized",),
    )
    page.model.set_files((conflicted,))
    shown = cell(page, 0, NOTES)
    assert shown.startswith(tr("Date conflict: {detail}", detail="the file name says 2020-01-01"))
    assert tr("Name changed: {detail}", detail="the name was normalized") in shown
    font = page.model.index(0, 0).data(Qt.ItemDataRole.FontRole)
    assert font is not None and font.bold()  # not by colour alone


def test_changing_the_folder_or_the_template_drops_the_preview(
    qtbot: QtBot, page: OrganizePage
) -> None:
    show_preview(qtbot, page)
    assert page.run_button.isEnabled()
    page.template_edit.setText("{type}/{name}{ext}")
    assert page.plan is None and page.model.rowCount() == 0
    assert not page.run_button.isEnabled()
    qtbot.waitUntil(
        lambda: page.template_status.text() == tr("The template is valid."), timeout=WAIT_MS
    )
    show_preview(qtbot, page)
    assert page.run_button.isEnabled()
    page.target_edit.setText(str(Path(page.target) / "more"))
    assert page.plan is None and not page.run_button.isEnabled()


def test_a_large_plan_shows_a_few_rows_and_counts_the_rest(
    qtbot: QtBot, page: OrganizePage
) -> None:
    page.model.limit = 4
    show_preview(qtbot, page)
    assert page.plan is not None
    total = len(page.plan.moves)
    assert total > 4 and page.model.rowCount() == 4
    assert str(total - 4) in page.more_label.text() and "4" in page.more_label.text()
    assert page.model.index(0, 0).data() is not None
    assert page.model.index(4, 0, QModelIndex()).data() is None
    assert page.run_button.isEnabled()  # every move still happens, not only the shown ones


def test_answering_no_changes_nothing(
    qtbot: QtBot, page: OrganizePage, tree: Expected, target: Path
) -> None:
    show_preview(qtbot, page)
    before = everything_below(tree.root)
    asked = page.confirm
    assert isinstance(asked, Asked)
    qtbot.mouseClick(page.run_button, Qt.MouseButton.LeftButton)
    assert len(asked.questions) == 1
    assert str(len(page.plan.moves if page.plan else ())) in asked.questions[0]
    assert str(target) in asked.questions[0] and "History page" in asked.questions[0]
    assert not page.worker.busy
    assert everything_below(tree.root) == before
    assert page.plan is not None and not page.result.isVisible()


def test_organize_then_undo_from_the_history_page_restores_the_tree(
    qtbot: QtBot, page: OrganizePage, worker: LibraryWorker, tree: Expected, target: Path
) -> None:
    before = files_below(tree.root)
    show_preview(qtbot, page)
    page.confirm = Asked(True)
    info = run_organize(qtbot, page)
    assert info.state == "done" and info.count("done") > 0
    after = files_below(tree.root)
    assert after != before and any(name.startswith("Sorted/") for name in after)
    assert sorted(v[0] for v in after.values()) == sorted(v[0] for v in before.values())
    assert page.result.isVisible()
    assert "History page" in page.result.toPlainText()
    assert f"session {info.session_id}" in page.result.toPlainText()
    assert page.plan is None and page.model.rowCount() == 0  # the old table is gone

    history = HistoryPage(worker)
    qtbot.addWidget(history)
    history.show()
    with qtbot.waitSignal(history.refreshed, timeout=WAIT_MS):
        history.refresh()
    (session,) = history.sessions
    assert session.kind == "organize"
    row_text = [str(history.table.item(0, c).text()) for c in range(7)]
    assert tr("Organizing into {folder}", folder=str(target)) in row_text[1]
    assert row_text[5].endswith("—")  # no space is freed by organizing
    asked = Asked(True)
    history.confirm = asked
    with qtbot.waitSignal(worker.job_finished, timeout=WAIT_MS):
        qtbot.mouseClick(history.undo_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: len(history.sessions) == 2, timeout=WAIT_MS)
    assert "before organizing" in asked.questions[0]  # says the files go back where they were
    assert "removed from" not in asked.questions[0]
    assert files_below(tree.root) == before


def test_history_describes_an_organize_session_in_its_own_words(
    qtbot: QtBot, page: OrganizePage, worker: LibraryWorker, target: Path
) -> None:
    show_preview(qtbot, page)
    page.confirm = Asked(True)
    run_organize(qtbot, page)
    history = HistoryPage(worker)
    qtbot.addWidget(history)
    with qtbot.waitSignal(history.refreshed, timeout=WAIT_MS):
        history.refresh()
    details = history.details.toPlainText()
    assert tr("Organizing into {folder}", folder=str(target)) in details
    assert tr("Template: {template}", template=ORGANIZE_TEMPLATE) in details
    assert tr("Files moved: {count}", count=len(page_moves(history))) in details
    assert "Removal" not in details and "Space freed" not in details


def page_moves(history: HistoryPage) -> range:
    """As many files as the session moved."""
    (session,) = history.sessions
    counts = session.summary["counts"]
    assert isinstance(counts, dict)
    return range(int(counts["done"]))


def test_a_refused_folder_is_said_and_nothing_moves(
    qtbot: QtBot, page: OrganizePage, tree: Expected, tmp_path: Path
) -> None:
    before = everything_below(tree.root)
    page.target_edit.setText(str(tmp_path / "elsewhere"))  # outside every folder of the library
    with qtbot.waitSignal(page.worker.job_finished, timeout=WAIT_MS):
        qtbot.mouseClick(page.preview_button, Qt.MouseButton.LeftButton)
    assert page.plan is None and not page.run_button.isEnabled()
    assert page.summary.text() and "Preview" not in page.summary.text()
    assert everything_below(tree.root) == before


# --- the window ---


def test_the_window_has_the_page_after_the_review_pages(
    qtbot: QtBot, worker: LibraryWorker
) -> None:
    """The review pages stay together, pictures, videos, then sounds; Organize follows."""
    window = MainWindow(worker)
    qtbot.addWidget(window)
    names = [window.nav.item(row).text() for row in range(window.nav.count())]
    assert names[names.index(tr("Bursts")) :] == [
        tr("Bursts"),
        tr("Similar videos"),
        tr("Clips"),
        tr("Similar sounds"),
        tr("Voice notes"),
        tr("Same tags"),
        tr("Organize"),
        tr("Tags"),
        tr("Rules"),
        tr("Import"),
        tr("Phone"),
        tr("History"),
    ]
    window.show_page(ORGANIZE)
    assert window.current_page == ORGANIZE and window.stack.currentWidget() is window.organize


# --- Arabic ---


@pytest.fixture
def arabic(qtbot: QtBot) -> Iterator[None]:
    use_language(i18n.ARABIC)
    yield
    use_language(i18n.ENGLISH)


@pytest.mark.usefixtures("arabic")
def test_the_page_in_arabic_is_right_to_left_with_no_english_left(
    qtbot: QtBot, worker: LibraryWorker, tree: Expected, target: Path, library_dir: Path
) -> None:
    page = OrganizePage(worker)
    qtbot.addWidget(page)
    page.show()
    page.choose_folder = lambda _parent: str(target)
    qtbot.mouseClick(page.choose_button, Qt.MouseButton.LeftButton)
    show_preview(qtbot, page)
    assert QApplication.layoutDirection() == RTL and page.isRightToLeft()
    assert page.model.rowCount() > 0
    texts = window_texts(page)
    assert ar.CATALOG["Preview"] in texts and ar.CATALOG["Organize…"] in texts
    assert any(text.startswith(ar.CATALOG["Source"]) for text in texts)
    allowed = {str(target), str(tree.root), str(tree.root.resolve()), str(library_dir)}
    for path in tree.root.rglob("*"):
        allowed.update((str(path), path.name))
    for file in page.plan.moves if page.plan else ():
        allowed.update((str(file.path), str(file.destination), file.destination.name))
    allowed.add(TEMPLATE_FIELDS)
    # The notes quote the library's own English messages (why a name changed): known gap.
    notes = ar.CATALOG["Name changed: {detail}"].split("{")[0]
    own = [t for t in texts if not strip_isolates(t).startswith(notes)]
    english = {t: left for t in own if (left := latin_left(t, allowed))}
    assert not english


def test_organizing_survives_a_change_of_language(qtbot: QtBot, worker: LibraryWorker) -> None:
    window = MainWindow(worker)
    qtbot.addWidget(window)
    window.show()
    window.show_page(ORGANIZE)
    try:
        window.set_language(i18n.ARABIC)
        assert window.current_page == ORGANIZE and window.organize.isRightToLeft()
        assert window.nav.currentItem().text() == ar.CATALOG["Organize"]
    finally:
        window.set_language(i18n.ENGLISH)
