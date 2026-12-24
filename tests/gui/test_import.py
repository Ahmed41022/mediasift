"""The Import page, offscreen: preview, confirm, import, import again, undo from History, Arabic."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from mediasift.api import ORGANIZE_TEMPLATE, ImportInfo
from mediasift.gui import i18n
from mediasift.gui.history import HistoryPage
from mediasift.gui.i18n import ar, strip_isolates, tr
from mediasift.gui.importing import ImportPage
from mediasift.gui.importing.text import plan_summary
from mediasift.gui.main_window import IMPORT, MainWindow, use_language
from mediasift.gui.organize.model import DESTINATION, SOURCE
from mediasift.gui.organize.text import TEMPLATE_FIELDS
from mediasift.gui.worker import LibraryWorker
from tests.actions.move_kit import everything_below, files_below
from tests.gui.conftest import WAIT_MS
from tests.gui.rtl_support import latin_left, window_texts
from tests.media.tree import Expected, build_tree

RTL = Qt.LayoutDirection.RightToLeft
TEMPLATE = "{type}/{year}/{name}{ext}"


class Asked:
    """A stand-in for the confirmation question: records what was asked, answers as told."""

    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.questions: list[str] = []

    def __call__(self, _parent: object, text: str) -> bool:
        self.questions.append(text)
        return self.answer


@pytest.fixture
def card(tmp_path: Path, tree: Expected) -> Expected:
    """A generated card outside the library: new pictures and one the library already holds."""
    made = build_tree(tmp_path / "card", seed=7)
    (made.root / "from the library.jpg").write_bytes(tree.media_paths[0].read_bytes())
    return made


@pytest.fixture
def target(tree: Expected) -> Path:
    return tree.root / "Imported"


@pytest.fixture
def page(qtbot: QtBot, worker: LibraryWorker, card: Expected, target: Path) -> Iterator[ImportPage]:
    """The page with a source and a folder chosen. The question is answered "no" until told."""
    made = ImportPage(worker)
    qtbot.addWidget(made)
    made.show()
    made.choose_source_folder = lambda _parent: str(card.root)
    made.choose_target_folder = lambda _parent: str(target)
    made.confirm = Asked(False)
    made.template_edit.setText(TEMPLATE)
    qtbot.mouseClick(made.choose_source_button, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(made.choose_target_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(
        lambda: made.template_status.text() == tr("The template is valid."), timeout=WAIT_MS
    )
    yield made


def show_preview(qtbot: QtBot, page: ImportPage) -> None:
    with qtbot.waitSignal(page.previewed, timeout=WAIT_MS):
        qtbot.mouseClick(page.preview_button, Qt.MouseButton.LeftButton)


def run_import(qtbot: QtBot, page: ImportPage) -> ImportInfo:
    with qtbot.waitSignal(page.imported, timeout=WAIT_MS) as done:
        qtbot.mouseClick(page.run_button, Qt.MouseButton.LeftButton)
    info = done.args[0]
    assert isinstance(info, ImportInfo)
    return info


def cell(page: ImportPage, row: int, column: int) -> str:
    return str(page.model.index(row, column).data(Qt.ItemDataRole.DisplayRole))


# --- the inputs ---


def test_the_buttons_follow_the_inputs(qtbot: QtBot, worker: LibraryWorker) -> None:
    page = ImportPage(worker)
    qtbot.addWidget(page)
    page.show()
    assert page.template == ORGANIZE_TEMPLATE
    assert not page.preview_button.isEnabled() and not page.run_button.isEnabled()
    page.choose_source_folder = lambda _parent: None  # the dialog was cancelled
    qtbot.mouseClick(page.choose_source_button, Qt.MouseButton.LeftButton)
    assert page.source == ""
    page.source_edit.setText("a card")
    assert not page.preview_button.isEnabled()  # no folder to copy into yet
    page.target_edit.setText("somewhere")
    assert page.preview_button.isEnabled()
    assert not page.run_button.isEnabled()  # nothing previewed


def test_a_bad_template_shows_the_parsers_message_and_blocks_the_preview(
    qtbot: QtBot, page: ImportPage
) -> None:
    page.template_edit.setText("{nonsense}/{name}{ext}")
    qtbot.waitUntil(lambda: "nonsense" in page.template_status.text(), timeout=WAIT_MS)
    assert not page.preview_button.isEnabled()
    page.use_default_template()
    qtbot.waitUntil(
        lambda: page.template_status.text() == tr("The template is valid."), timeout=WAIT_MS
    )
    assert page.preview_button.isEnabled()


# --- preview, confirm, import ---


def test_preview_fills_the_table_lists_known_content_and_changes_nothing(
    qtbot: QtBot, page: ImportPage, tree: Expected, card: Expected, target: Path
) -> None:
    before_card, before_library = everything_below(card.root), everything_below(tree.root)
    show_preview(qtbot, page)
    plan = page.plan
    assert plan is not None and plan.files
    assert page.model.rowCount() == len(plan.files) and page.model.columnCount() == 5
    planned = {str(file.source): str(file.destination) for file in plan.files}
    for row in range(page.model.rowCount()):
        assert planned[cell(page, row, SOURCE)] == cell(page, row, DESTINATION)
        assert cell(page, row, DESTINATION).startswith(str(target))
    assert page.new_bytes == sum(Path(source).stat().st_size for source in planned)
    assert page.summary.text() == plan_summary(plan, page.new_bytes)
    assert page.run_button.isEnabled()
    listed = page.left_out.toPlainText()
    assert page.left_out.isVisible() and plan.known
    held = tree.media_paths[0].read_bytes()  # the card's copy matches a file the library holds
    assert any(k.match.read_bytes() == held for k in plan.known if k.code == "in_library")
    for known in plan.known:
        assert str(known.source) in listed and str(known.match) in listed
    assert everything_below(card.root) == before_card
    assert everything_below(tree.root) == before_library
    assert not target.exists()


def test_changing_an_input_drops_the_preview(qtbot: QtBot, page: ImportPage) -> None:
    show_preview(qtbot, page)
    assert page.run_button.isEnabled()
    page.source_edit.setText(page.source + "/")
    assert page.plan is None and page.model.rowCount() == 0 and not page.run_button.isEnabled()
    show_preview(qtbot, page)
    page.template_edit.setText("{type}/{name}{ext}")
    assert page.plan is None and not page.run_button.isEnabled()


def test_a_large_plan_shows_a_few_rows_and_counts_the_rest(qtbot: QtBot, page: ImportPage) -> None:
    page.model.limit = 3
    show_preview(qtbot, page)
    assert page.plan is not None
    total = len(page.plan.files)
    assert total > 3 and page.model.rowCount() == 3
    assert str(total - 3) in page.more_label.text()
    assert page.model.index(3, 0, QModelIndex()).data() is None
    assert page.run_button.isEnabled()  # every new file is still copied, not only the shown ones


def test_answering_no_changes_nothing(
    qtbot: QtBot, page: ImportPage, tree: Expected, card: Expected, target: Path
) -> None:
    show_preview(qtbot, page)
    before_card, before_library = everything_below(card.root), everything_below(tree.root)
    asked = page.confirm
    assert isinstance(asked, Asked)
    qtbot.mouseClick(page.run_button, Qt.MouseButton.LeftButton)
    assert len(asked.questions) == 1
    question = asked.questions[0]
    assert str(len(page.plan.files if page.plan else ())) in question
    assert str(card.root) in question and str(target) in question and "History page" in question
    assert not page.worker.busy
    assert everything_below(card.root) == before_card
    assert everything_below(tree.root) == before_library
    assert page.plan is not None and not page.result.isVisible()


def test_import_then_again_then_undo_from_the_history_page(
    qtbot: QtBot,
    page: ImportPage,
    worker: LibraryWorker,
    tree: Expected,
    card: Expected,
    target: Path,
) -> None:
    before_card, before_library = everything_below(card.root), files_below(tree.root)
    show_preview(qtbot, page)
    page.confirm = Asked(True)
    info = run_import(qtbot, page)
    assert info.state == "done" and info.count("done") > 0
    copied = [p for p in target.rglob("*") if p.is_file()]
    assert len(copied) == info.count("done")
    assert everything_below(card.root) == before_card  # the source is only read
    assert page.result.isVisible()
    assert f"session {info.session_id}" in page.result.toPlainText()
    assert "History page" in page.result.toPlainText()
    assert page.plan is None and page.model.rowCount() == 0

    show_preview(qtbot, page)  # nothing new is left: the second preview says so
    assert page.plan is not None and page.plan.files == () and page.model.rowCount() == 0
    assert not page.run_button.isEnabled()

    history = HistoryPage(worker)
    qtbot.addWidget(history)
    history.show()
    with qtbot.waitSignal(history.refreshed, timeout=WAIT_MS):
        history.refresh()
    (session,) = history.sessions
    assert session.kind == "import"
    row = [str(history.table.item(0, c).text()) for c in range(7)]
    assert tr("Importing from {source}", source=str(card.root)) in row[1]
    assert row[5].endswith("—")  # nothing is freed by importing
    details = history.details.toPlainText()
    assert tr("Files copied: {count}", count=info.count("done")) in details
    assert tr("Copied into: {folder}", folder=str(target)) in details
    assert "Removal" not in details and "Space freed" not in details

    asked = Asked(True)
    history.confirm = asked
    with qtbot.waitSignal(worker.job_finished, timeout=WAIT_MS):
        qtbot.mouseClick(history.undo_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: len(history.sessions) == 2, timeout=WAIT_MS)
    assert "quarantine" in asked.questions[0] and "source" in asked.questions[0]
    assert "not touched" in asked.questions[0] and "removed from" not in asked.questions[0]
    assert files_below(tree.root) == before_library
    assert everything_below(card.root) == before_card


def test_a_refused_source_is_said_and_nothing_is_copied(
    qtbot: QtBot, page: ImportPage, tree: Expected
) -> None:
    before = everything_below(tree.root)
    page.source_edit.setText(str(tree.root))  # a folder of the library is not a source
    with qtbot.waitSignal(page.worker.job_finished, timeout=WAIT_MS):
        qtbot.mouseClick(page.preview_button, Qt.MouseButton.LeftButton)
    assert page.plan is None and not page.run_button.isEnabled()
    assert page.summary.text() and "Preview" not in page.summary.text()
    assert everything_below(tree.root) == before


# --- the window ---


def test_the_window_has_the_page_after_organize(qtbot: QtBot, worker: LibraryWorker) -> None:
    window = MainWindow(worker)
    qtbot.addWidget(window)
    names = [window.nav.item(row).text() for row in range(window.nav.count())]
    titles = ("Organize", "Tags", "Rules", "Import", "Phone", "History")
    assert names[-6:] == [tr(title) for title in titles]
    window.show_page(IMPORT)
    assert window.current_page == IMPORT and window.stack.currentWidget() is window.importing


# --- Arabic ---


@pytest.fixture
def arabic(qtbot: QtBot) -> Iterator[None]:
    use_language(i18n.ARABIC)
    yield
    use_language(i18n.ENGLISH)


@pytest.mark.usefixtures("arabic")
def test_the_page_in_arabic_is_right_to_left_with_no_english_left(
    qtbot: QtBot,
    worker: LibraryWorker,
    tree: Expected,
    card: Expected,
    target: Path,
    library_dir: Path,
) -> None:
    page = ImportPage(worker)
    qtbot.addWidget(page)
    page.show()
    page.choose_source_folder = lambda _parent: str(card.root)
    page.choose_target_folder = lambda _parent: str(target)
    qtbot.mouseClick(page.choose_source_button, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(page.choose_target_button, Qt.MouseButton.LeftButton)
    show_preview(qtbot, page)
    assert QApplication.layoutDirection() == RTL and page.isRightToLeft()
    assert page.source_edit.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert page.model.rowCount() > 0
    texts = window_texts(page)
    assert ar.CATALOG["Preview"] in texts and ar.CATALOG["Import…"] in texts
    allowed = {str(target), str(tree.root), str(tree.root.resolve()), str(library_dir)}
    allowed.update((str(card.root), str(card.root.resolve())))
    for path in [*tree.root.rglob("*"), *card.root.rglob("*")]:
        allowed.update((str(path), path.name))
    for file in page.plan.files if page.plan else ():
        allowed.update((str(file.source), str(file.destination), file.destination.name))
    allowed.add(TEMPLATE_FIELDS)
    # The notes quote the library's own English messages (why a name changed): known gap.
    notes = ar.CATALOG["Name changed: {detail}"].split("{")[0]
    own = [t for t in texts if not strip_isolates(t).startswith(notes)]
    english = {t: left for t in own if (left := latin_left(t, allowed))}
    assert not english


def test_importing_survives_a_change_of_language(qtbot: QtBot, worker: LibraryWorker) -> None:
    window = MainWindow(worker)
    qtbot.addWidget(window)
    window.show()
    window.show_page(IMPORT)
    try:
        window.set_language(i18n.ARABIC)
        assert window.current_page == IMPORT and window.importing.isRightToLeft()
        assert window.nav.item(window.nav.count() - 3).text() == ar.CATALOG["Import"]
    finally:
        window.set_language(i18n.ENGLISH)
