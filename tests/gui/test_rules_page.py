"""The Rules page on a small real library of identical pictures in several folders, where the
folder rules decide which copy is kept."""

from __future__ import annotations

import json
import shutil
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox
from pytestqt.qtbot import QtBot

from mediasift.api import (
    AUDIO_TAGS,
    EXACT,
    KINDS,
    SIMILAR,
    SIMILAR_VIDEO,
    VIDEO_CLIP,
    JobContext,
    Library,
    RuleChanges,
    RulePreview,
)
from mediasift.gui import i18n
from mediasift.gui.i18n import ar, ar_reasons, tr
from mediasift.gui.jobs import stage_title
from mediasift.gui.main_window import MainWindow, use_language
from mediasift.gui.rules import RulesPage
from mediasift.gui.rules.draft import NEUTRAL, PREFER
from mediasift.gui.rules.page import RulesState
from mediasift.gui.rules.text import preview_text, rule_words
from mediasift.gui.rules.widgets import NAMES_ROLE, FolderList
from mediasift.gui.worker import LibraryWorker
from mediasift.keeper.ruleset import MAX_EXAMPLES, RULE_TEXTS, STAGE_PREVIEW
from tests.gui.conftest import WAIT_MS
from tests.gui.review_support import ask, open_worker
from tests.gui.rtl_support import gui_tr_calls, latin_left, window_texts
from tests.media.images import save_jpeg, scene

EDITABLE = tuple(kind for kind in KINDS if kind not in (VIDEO_CLIP, AUDIO_TAGS))
TRIP = "Trip [2020]"
# Which folder of each pair the built-in rules keep: Camera and Pictures are preferred.
PAIRS = (
    ("Camera/one.jpg", "Scans/one.jpg"),
    ("Camera/two.jpg", "Scans/two.jpg"),
    ("Other/three.jpg", f"{TRIP}/deep/three.jpg"),
    ("Other/four.jpg", "Spare/four.jpg"),
)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("rules")
    for number, (first, second) in enumerate(PAIRS):
        save_jpeg(scene(number + 3, (120, 90)), base / "media" / first, quality=85)
        (base / "media" / second).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(base / "media" / first, base / "media" / second)
    return base


@pytest.fixture
def media(built: Path, tmp_path: Path) -> Path:
    return shutil.copytree(built / "media", tmp_path / "media")


@pytest.fixture
def folder(media: Path, tmp_path: Path) -> Path:
    """Scanned, exact duplicates found and suggested; the user decided the group of "four"."""
    with Library.open(tmp_path / "library") as library:
        library.add_root(media)
        library.scan()
        library.find_exact()
        library.suggest(EXACT)
        for group in library.list_groups(EXACT).groups:
            spare = next((m for m in group.members if m.path.parent.name == "Spare"), None)
            if spare is not None:
                library.decide_many(group.id, {m.file_id: "keep" for m in group.members})
    return tmp_path / "library"


@pytest.fixture
def library_worker(folder: Path) -> Iterator[LibraryWorker]:
    made = open_worker(folder)
    yield made
    assert made.close()


def shown(qtbot: QtBot, page: RulesPage) -> RulesPage:
    qtbot.addWidget(page)
    page.confirm = lambda *_: True
    page.resize(1100, 800)
    page.show()
    page.refresh()
    qtbot.waitUntil(lambda: page.loaded is not None, timeout=WAIT_MS)
    return page


@pytest.fixture
def page(qtbot: QtBot, library_worker: LibraryWorker) -> RulesPage:
    return shown(qtbot, RulesPage(library_worker))


def choose_kind(qtbot: QtBot, page: RulesPage, kind: str) -> None:
    page.kind_box.setCurrentIndex(page.kind_box.findData(kind))
    qtbot.waitUntil(
        lambda: page.loaded is not None and page.loaded.info.kind == kind, timeout=WAIT_MS
    )


def set_level(page: RulesPage, code: str, level: str) -> None:
    box = page.editor.rows[code].box
    box.setCurrentIndex(box.findData(level))


def names(folders: FolderList) -> list[list[str]]:
    return [folders.list.item(i).data(NAMES_ROLE) for i in range(folders.list.count())]


def pick(folders: FolderList, name: str) -> None:
    row = next(i for i, found in enumerate(names(folders)) if found[0] == name)
    folders.list.setCurrentRow(row)


def add(folders: FolderList, text: str) -> None:
    folders.input.setText(text)
    folders.add_button.click()


def run(qtbot: QtBot, page: RulesPage, button: str) -> None:
    """Press a button that starts a job, and wait for its answer to be shown."""
    getattr(page, f"{button}_button").click()
    qtbot.waitUntil(lambda: not page._busy and not page.worker.busy, timeout=WAIT_MS)
    qtbot.waitUntil(lambda: page.loaded is not None, timeout=WAIT_MS)


def rules_file(folder: Path) -> dict[str, object]:
    path = folder / "rules.json"
    return json.loads(path.read_text(encoding="utf-8"))["kinds"] if path.exists() else {}


Kept = dict[int, set[str]]


def kept(qtbot: QtBot, worker: LibraryWorker) -> Kept:
    """The paths kept in each exact group."""

    def read(library: Library) -> Kept:
        return {
            group.id: {str(m.path) for m in group.members if m.decision == "keep"}
            for group in library.list_groups(EXACT).groups
        }

    found: Kept = ask(qtbot, worker, read)
    return found


def prefer_scans(page: RulesPage) -> None:
    pick(page.editor.prefer, "Camera")
    page.editor.prefer.remove_button.click()
    add(page.editor.prefer, "Scans")


# --- what is shown ---


@pytest.mark.parametrize("kind", EDITABLE)
def test_the_rules_are_shown_as_the_library_lists_them(
    qtbot: QtBot, page: RulesPage, library_worker: LibraryWorker, kind: str
) -> None:
    choose_kind(qtbot, page, kind)
    info = ask(qtbot, library_worker, lambda library: library.keeper_rules(kind))

    editor = page.editor
    assert list(editor.rows) == [rule.code for rule in info.rules]
    for part, ordered in ((editor._ordered, True), (editor._weighed, False)):
        found = [part.itemAt(i).widget().objectName() for i in range(part.count())]
        assert found == [f"rule_{r.code}" for r in info.rules if r.ordered is ordered]
    for rule in info.rules:
        row = editor.rows[rule.code]
        assert row.title.text() == rule.title and row.text.text() == rule.text
        assert [row.box.itemData(i) for i in range(row.box.count())] == list(rule.levels)
        assert row.box.currentData() == rule.level and row.mark.isHidden()
        assert row.box.isHidden() is rule.fixed and row.lock.isHidden() is not rule.fixed
        if rule.fixed:
            assert rule.why_fixed in row.lock.text()
    assert page.status.text() == "No unsaved changes."
    assert not page.save_button.isEnabled() and not page.discard_button.isEnabled()


@pytest.mark.parametrize("kind", (VIDEO_CLIP, AUDIO_TAGS))
def test_a_kind_that_cannot_be_edited_shows_its_note_and_no_controls(
    qtbot: QtBot, page: RulesPage, kind: str
) -> None:
    choose_kind(qtbot, page, kind)

    assert page.loaded is not None
    assert page.note.isVisible() and page.note.text() == page.loaded.info.note
    for widget in (page.editor, page.try_button, page.save_button, page.built_in_button):
        assert not widget.isVisible(), widget.objectName()


# --- every control changes the draft, and only the draft ---


def test_every_control_changes_only_the_draft(
    qtbot: QtBot, page: RulesPage, folder: Path, library_worker: LibraryWorker
) -> None:
    before = kept(qtbot, library_worker)
    editor, drafts = page.editor, page.state.drafts

    set_level(page, "name", "high")
    assert drafts[EXACT].changes() == RuleChanges({"name": "high"})
    assert not editor.rows["name"].mark.isHidden()
    assert page.status.text() == "Changes not tried and not saved."
    assert page.save_button.isEnabled()
    set_level(page, "name", "normal")
    assert not drafts and editor.rows["name"].mark.isHidden()

    editor.first_box.setChecked(True)
    assert drafts[EXACT].changes().folders_first is True
    editor.first_box.setChecked(False)
    assert not drafts

    add(editor.avoid, "Old scans")
    assert drafts[EXACT].changes().folders == {"Old scans": "avoid"}
    assert ["Old scans"] in names(editor.avoid) and editor.avoid.input.text() == ""
    pick(editor.avoid, "Old scans")
    editor.avoid.remove_button.click()
    assert not drafts

    pick(editor.prefer, "Camera")
    editor.prefer.remove_button.click()
    assert drafts[EXACT].changes().folders == {"Camera": NEUTRAL}
    assert "Camera" in editor.neutral.text() and ["Camera"] not in names(editor.prefer)
    page.discard_button.click()
    assert not drafts and ["Camera"] in names(editor.prefer)

    editor.choose_folder = lambda _: f"/home/sara/{TRIP}"
    editor.prefer.choose_button.click()
    escaped = "/home/sara/Trip [[]2020]"
    assert drafts[EXACT].changes().folders == {escaped: PREFER, f"{escaped}/*": PREFER}
    assert [escaped, f"{escaped}/*"] in names(editor.prefer)
    assert editor.prefer.selected() == [escaped, f"{escaped}/*"], "what was added is seen"

    add(editor.prefer, "/")
    assert "not the name of a folder" in page.message.text()

    assert rules_file(folder) == {} and kept(qtbot, library_worker) == before


def test_a_rule_that_is_off_shows_what_that_can_cost(qtbot: QtBot, page: RulesPage) -> None:
    choose_kind(qtbot, page, SIMILAR_VIDEO)
    row = page.editor.rows["video_resolution"]
    assert row.warning.isHidden()

    set_level(page, "video_resolution", "off")
    assert not row.warning.isHidden()
    assert RULE_TEXTS["video_resolution"].cost in row.warning.text()
    set_level(page, "video_resolution", "first")
    assert row.warning.isHidden()


def test_the_better_picture_rule_is_one_of_those_in_order(qtbot: QtBot, page: RulesPage) -> None:
    choose_kind(qtbot, page, SIMILAR)
    row = page.editor.rows["lesser_copy"]
    assert page.editor._ordered.indexOf(row) >= 0 and row.title.text() == "Plainly better picture"

    set_level(page, "lesser_copy", "off")

    assert not row.warning.isHidden() and RULE_TEXTS["lesser_copy"].cost in row.warning.text()


def test_each_kind_has_its_own_draft(qtbot: QtBot, page: RulesPage) -> None:
    set_level(page, "name", "off")
    choose_kind(qtbot, page, SIMILAR)
    assert page.editor.rows["name"].box.currentData() == "normal"
    assert page.status.text() == "No unsaved changes. Also not saved: Exact duplicates."
    choose_kind(qtbot, page, EXACT)
    assert page.editor.rows["name"].box.currentData() == "off"
    page.refresh()  # as the window does when the page is shown again
    qtbot.wait(100)
    assert page.editor.rows["name"].box.currentData() == "off"


# --- try, save, suggest ---


def tried(qtbot: QtBot, worker: LibraryWorker, changes: RuleChanges) -> RulePreview:
    found = ask(qtbot, worker, lambda library: library.preview_keeper_rules(EXACT, changes))
    assert isinstance(found, RulePreview)
    return found


def test_try_shows_what_the_library_says_and_saves_nothing(
    qtbot: QtBot, page: RulesPage, folder: Path, library_worker: LibraryWorker
) -> None:
    before = kept(qtbot, library_worker)
    prefer_scans(page)

    run(qtbot, page, "try")

    expected = tried(qtbot, library_worker, page.draft.changes())
    assert expected.changed == 2 and expected.yours == 1
    assert page.editor.result.toPlainText() == preview_text(expected)
    assert "Groups that would keep another file: 2" in page.editor.result.toPlainText()
    assert "Groups that stay as you decided them: 1" in page.editor.result.toPlainText()
    assert page.editor.tabs.currentWidget() is page.editor.result
    assert page.status.text() == "Changes tried, but not saved."
    assert rules_file(folder) == {} and kept(qtbot, library_worker) == before

    set_level(page, "name", "low")  # what was tried is no longer what is on the page
    assert page.editor.result.toPlainText() == ""
    assert page.status.text() == "Changes not tried and not saved."


def test_saving_and_suggesting_gives_what_the_preview_promised(
    qtbot: QtBot, page: RulesPage, folder: Path, library_worker: LibraryWorker
) -> None:
    before = kept(qtbot, library_worker)
    prefer_scans(page)
    run(qtbot, page, "try")
    promised = page.preview
    assert promised is not None and 0 < len(promised.examples) <= MAX_EXAMPLES

    run(qtbot, page, "save")

    assert rules_file(folder)[EXACT] == {"folders": {"Camera": "neutral", "Scans": "prefer"}}
    assert kept(qtbot, library_worker) == before  # saving decides nothing
    assert not page.state.drafts and page.suggest_button.isVisible()
    assert page.saved_label.isVisible() and page.status.text() == "No unsaved changes."

    run(qtbot, page, "suggest")

    after = kept(qtbot, library_worker)
    changed = {group for group in after if after[group] != before[group]}
    assert changed == {example.group_id for example in promised.examples}
    for example in promised.examples:
        assert example.then is not None
        assert after[example.group_id] == {str(example.then.path)}
    assert any(len(paths) == 2 for paths in after.values()), "the user's decision survives"
    assert not page.suggest_button.isVisible() and "Suggested again" in page.message.text()


def test_back_to_the_built_in_rules_is_tried_before_it_is_saved(
    qtbot: QtBot, page: RulesPage, folder: Path, library_worker: LibraryWorker
) -> None:
    assert not page.built_in_button.isEnabled()  # nothing differs from them
    prefer_scans(page)
    set_level(page, "name", "off")
    run(qtbot, page, "save")
    run(qtbot, page, "suggest")
    qtbot.waitUntil(lambda: page.built_in_button.isEnabled(), timeout=WAIT_MS)

    page.built_in_button.click()

    assert page.editor.rows["name"].box.currentData() == "normal"
    assert ["Camera"] in names(page.editor.prefer) and ["Scans"] not in names(page.editor.prefer)
    assert page.status.text().startswith("Back to the built-in rules.")
    assert EXACT in rules_file(folder)  # only the draft so far
    run(qtbot, page, "try")
    assert page.preview is not None and page.preview.changed == 2

    run(qtbot, page, "save")

    assert rules_file(folder) == {}
    assert page.loaded is not None and not page.loaded.info.changed


def test_a_chosen_folder_counts_with_everything_below_it(
    qtbot: QtBot, page: RulesPage, media: Path
) -> None:
    page.editor.choose_folder = lambda _: str(media / TRIP)
    page.editor.prefer.choose_button.click()

    run(qtbot, page, "try")

    assert page.preview is not None
    then = [e.then.path for e in page.preview.examples if e.then is not None]
    assert then == [media / TRIP / "deep" / "three.jpg"]


def test_a_preview_can_be_cancelled(
    qtbot: QtBot, page: RulesPage, library_worker: LibraryWorker
) -> None:
    release = threading.Event()

    def block(library: Library, job: JobContext) -> None:
        release.wait(WAIT_MS / 1000)

    set_level(page, "name", "off")
    library_worker.submit("something else", block, quiet=True)
    page.try_button.click()
    assert not page.editor.isEnabled() and not page.try_button.isEnabled()

    library_worker.cancel()  # what the Cancel button of the job panel does
    release.set()
    qtbot.waitUntil(lambda: not library_worker.busy, timeout=WAIT_MS)

    assert page.message.text() == "Stopped." and page.preview is None
    assert page.editor.result.toPlainText() == ""
    assert page.editor.isEnabled() and page.try_button.isEnabled()
    assert page.state.drafts[EXACT].levels == {"name": "off"}


def test_another_job_makes_what_was_tried_out_of_date(
    qtbot: QtBot, page: RulesPage, library_worker: LibraryWorker
) -> None:
    prefer_scans(page)
    run(qtbot, page, "try")

    library_worker.submit("another", lambda library, job: library.suggest(EXACT, job))
    qtbot.waitUntil(lambda: not library_worker.busy, timeout=WAIT_MS)

    assert page.preview is None and page.editor.result.toPlainText() == ""
    assert page.state.drafts


# --- a damaged file ---


def test_a_damaged_file_is_said_and_reset_only_when_confirmed(
    qtbot: QtBot, library_worker: LibraryWorker, folder: Path
) -> None:
    (folder / "rules.json").write_text("{not json", encoding="utf-8")
    page = RulesPage(library_worker)
    qtbot.addWidget(page)
    asked: list[str] = []
    page.confirm = lambda _parent, text: bool(asked.append(text))  # says no
    page.show()
    page.refresh()
    qtbot.waitUntil(lambda: page.error.isVisible(), timeout=WAIT_MS)

    assert "rules.json" in page.error.text() and "mediasift rules --reset" in page.error.text()
    assert not page.editor.isVisible() and not page.save_button.isVisible()
    page.reset_all_button.click()
    assert not library_worker.busy, "nothing was started"
    assert len(asked) == 1 and (folder / "rules.json").read_text(encoding="utf-8") == "{not json"

    page.confirm = lambda *_: True
    page.reset_all_button.click()
    qtbot.waitUntil(lambda: page.loaded is not None, timeout=WAIT_MS)

    assert (folder / "rules.damaged.json").read_text(encoding="utf-8") == "{not json"
    assert rules_file(folder) == {} and page.editor.isVisible()
    assert not page.error.isVisible() and not page.reset_all_button.isVisible()


# --- keyboard ---


def test_the_page_can_be_used_from_the_keyboard(qtbot: QtBot, page: RulesPage) -> None:
    editor, drafts = page.editor, page.state.drafts
    box = editor.rows["name"].box
    assert box.focusPolicy() == Qt.FocusPolicy.StrongFocus and box.accessibleName() == "File name"

    qtbot.keyClick(box, Qt.Key.Key_Down)
    assert drafts[EXACT].levels == {"name": "high"}
    qtbot.keyClick(box, Qt.Key.Key_Up)
    assert not drafts

    qtbot.keyClick(editor.first_box, Qt.Key.Key_Space)
    assert drafts[EXACT].folders_first is True
    qtbot.keyClick(editor.first_box, Qt.Key.Key_Space)

    qtbot.keyClicks(editor.prefer.input, "Old")
    qtbot.keyClick(editor.prefer.input, Qt.Key.Key_Return)
    assert drafts[EXACT].changes().folders == {"Old": PREFER}
    pick(editor.prefer, "Old")
    page.activateWindow()
    qtbot.waitUntil(page.isActiveWindow, timeout=WAIT_MS)  # shortcuts need it
    editor.prefer.list.setFocus()
    qtbot.keyClick(editor.prefer.list, Qt.Key.Key_Delete)
    assert not drafts

    reached = set()
    widget = page.kind_box
    for _ in range(200):
        widget = widget.nextInFocusChain()
        if widget.focusPolicy() & Qt.FocusPolicy.TabFocus and widget.isVisibleTo(page):
            reached.add(widget.objectName())
    assert {"level_name", "preferFoldersInput", "foldersFirst", "rulesTry"} <= reached


def test_the_wheel_over_a_level_changes_nothing_unless_it_has_the_focus(
    qtbot: QtBot, page: RulesPage
) -> None:
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    box: QComboBox = page.editor.rows["name"].box
    wheel = QWheelEvent(
        QPointF(5, 5),
        QPointF(5, 5),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(box, wheel)

    assert box.currentData() == "normal" and not page.state.drafts


# --- the window ---


def window_on(qtbot: QtBot, worker: LibraryWorker) -> MainWindow:
    window = MainWindow(worker)
    qtbot.addWidget(window)
    window.show()
    window.show_page("rules")
    qtbot.waitUntil(lambda: window.rules.loaded is not None, timeout=WAIT_MS)
    return window


def test_a_draft_survives_leaving_the_page_and_closing_asks(
    qtbot: QtBot, library_worker: LibraryWorker
) -> None:
    window = window_on(qtbot, library_worker)
    assert window.nav.item(window._keys.index("tags") + 1).text() == "Rules"
    set_level(window.rules, "name", "off")

    window.show_page("overview")
    window.show_page("rules")
    qtbot.wait(100)
    assert window.rules.editor.rows["name"].box.currentData() == "off"

    asked: list[str] = []
    window.rules.confirm = lambda _parent, text: bool(asked.append(text))  # says no
    assert not window.close() and window.isVisible()
    assert asked and "Exact duplicates" in asked[0]
    assert library_worker.directory is not None
    assert ask(qtbot, library_worker, lambda library: library.writable)  # nothing was shut

    window.rules.confirm = lambda *_: True
    assert window.close()


def test_a_draft_survives_a_change_of_language(qtbot: QtBot, library_worker: LibraryWorker) -> None:
    window = window_on(qtbot, library_worker)
    set_level(window.rules, "name", "off")
    try:
        window.set_language(i18n.ARABIC)
        qtbot.waitUntil(lambda: window.rules.loaded is not None, timeout=WAIT_MS)
        assert window.rules.editor.rows["name"].box.currentData() == "off"
        assert window.rules.status.text() == ar.CATALOG["Changes not tried and not saved."]
        qtbot.waitUntil(lambda: window.retired_pages == 0, timeout=WAIT_MS)
    finally:
        use_language(i18n.ENGLISH)
        window.rules.confirm = lambda *_: True


def test_a_window_without_a_draft_closes_without_a_question(
    qtbot: QtBot, library_worker: LibraryWorker
) -> None:
    window = window_on(qtbot, library_worker)
    window.rules.confirm = lambda *_: pytest.fail("there is nothing to ask about")
    assert window.close()


# --- Arabic ---


def test_every_rule_of_every_kind_has_the_librarys_words_and_arabic_ones(
    qtbot: QtBot, page: RulesPage, library_worker: LibraryWorker
) -> None:
    infos = [
        ask(qtbot, library_worker, lambda library, k=kind: library.keeper_rules(k))
        for kind in KINDS
    ]
    rules = {rule.code: rule for info in infos for rule in info.rules}
    assert set(rules) <= set(RULE_TEXTS)
    for rule in rules.values():
        assert rule_words(rule) == (rule.title, rule.text, rule.cost), rule.code
    i18n.set_language(i18n.ARABIC)
    for rule in rules.values():
        for english, arabic in zip(
            (rule.title, rule.text, rule.cost), rule_words(rule), strict=True
        ):
            left = latin_left(arabic, ALLOWED)
            assert not left and (arabic != english or not english), (rule.code, left)


def test_every_text_of_the_page_has_an_arabic_entry() -> None:
    texts, problems = gui_tr_calls()
    assert not problems and not texts - set(ar.CATALOG) - set(ar_reasons.CATALOG)
    i18n.set_language(i18n.ARABIC)
    assert not latin_left(stage_title(STAGE_PREVIEW))


ALLOWED = {
    "Downloads",
    "Camera",
    "Pictures",
    "JPEG and WebP",
    "HEIC, PNG and TIFF",
    "FLAC, ALAC, WAV",
    "JPEG",
    "HDR",
    "MP3",
    "Scans*",
    "DCIM",
    "Photos",
    "Music",
    "WhatsApp*",
    "Telegram*",
    "Download",
    "Cache",
    ".cache",
    "Thumbnails",
    ".thumbnails",
}


@pytest.mark.parametrize("kind", (EXACT, SIMILAR_VIDEO, AUDIO_TAGS))
def test_the_page_in_arabic_is_right_to_left_and_has_no_english_left(
    qtbot: QtBot, library_worker: LibraryWorker, media: Path, kind: str
) -> None:
    try:
        use_language(i18n.ARABIC)
        page = shown(qtbot, RulesPage(library_worker, RulesState(kind=kind)))
        if kind == EXACT:
            prefer_scans(page)
            run(qtbot, page, "try")
            assert page.preview is not None and page.preview.examples
            assert tr("Kept now:") in page.editor.result.toPlainText()
            for example in page.preview.examples:  # said in Arabic, not as the library wrote it
                assert example.why and example.why not in page.editor.result.toPlainText()
        assert page.isRightToLeft()
        option = page.editor.result.document().defaultTextOption()
        assert option.alignment() & Qt.AlignmentFlag.AlignRight
        allowed = ALLOWED | {str(p) for p in media.rglob("*")} | {"Scans"}
        left = {t: found for t in window_texts(page) if (found := latin_left(t, allowed))}
        assert not left
    finally:
        use_language(i18n.ENGLISH)
