"""The Organize page: pick a folder and a template, preview every move, then move the files.

Photos and videos are filed by their dates and music by its tags. Each has its own template,
and they are never moved together: a song has no date worth a folder, and a photo no album.

Nothing changes on disk until the person has seen the table and said yes. The plan is made
by a job on the library worker and comes back whole; the table shows the first few thousand
rows and says how many are left. Moving is a job too, and its result tells where to find
Undo (the History page), since every move is logged first.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import (
    MUSIC_TEMPLATE,
    ORGANIZE_TEMPLATE,
    SIMILAR_AUDIO,
    JobContext,
    Library,
    OrganizeInfo,
    OrganizePlanInfo,
    ffmpeg_problem,
)
from mediasift.api import check_template as api_check_template
from mediasift.gui.common import describe_error, no_ffmpeg_text
from mediasift.gui.flow import FlowLayout, WrapLabel
from mediasift.gui.i18n import isolate_in_rtl, tr
from mediasift.gui.messages import library_text
from mediasift.gui.organize.model import (
    DATE,
    DATE_SOURCE,
    DESTINATION,
    NOTES,
    SOURCE,
    PlanModel,
)
from mediasift.gui.organize.text import (
    MUSIC_FIELDS,
    TAGS_UNREAD,
    TEMPLATE_FIELDS,
    confirmation_text,
    describe_result,
    folder_count,
    left_out_text,
    leftovers_text,
    plan_summary,
)
from mediasift.gui.waveforms import let_go_of_files
from mediasift.gui.worker import LibraryWorker

FolderChooser = Callable[[QWidget], str | None]
Confirmer = Callable[[QWidget, str], bool]

PICTURE_TYPES = ("image", "video")
CHECK_DELAY_MS = 300
LEFT_OUT_LINES = 200


@dataclass(frozen=True, slots=True)
class Wanted:
    """What to plan and to do: the table on show belongs to one of these."""

    target: str
    template: str
    music: bool = False
    include_untagged: bool = False

    def plan(self, library: Library, job: JobContext) -> OrganizePlanInfo:
        if self.music:
            return library.music_plan(self.target, self.template, None, self.include_untagged, job)
        return library.organize_plan(self.target, self.template, None, PICTURE_TYPES, job)

    def organize(self, library: Library, job: JobContext) -> tuple[OrganizePlanInfo, OrganizeInfo]:
        if self.music:
            return library.organize_music(
                self.target, self.template, None, self.include_untagged, job
            )
        return library.organize(self.target, self.template, None, PICTURE_TYPES, job)


def ask_for_target(parent: QWidget) -> str | None:
    """The system's folder dialog. Tests replace it."""
    chosen = QFileDialog.getExistingDirectory(parent, tr("Choose the folder to organize into"))
    return chosen or None


def ask_to_confirm(parent: QWidget, text: str) -> bool:
    """The system's yes/no question. Tests replace it."""
    answer = QMessageBox.question(
        parent,
        tr("Organize the files"),
        text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes


def check_template(_library: Library, _job: JobContext, template: str) -> str | None:
    """The parser's message when ``template`` cannot be used, None when it can.

    Parsing only: nothing in the library or on disk is read, so it can run on every edit.
    """
    return api_check_template(template)


class OrganizePage(QWidget):
    """Folder, template, preview table, and the button that moves the files."""

    previewed = Signal()  # a plan is shown
    organized = Signal(object)  # the OrganizeInfo of a finished run

    def __init__(self, worker: LibraryWorker, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("organizePage")
        self.worker = worker
        self.choose_folder: FolderChooser = ask_for_target
        self.confirm: Confirmer = ask_to_confirm
        self.plan: OrganizePlanInfo | None = None
        self._planned_for: Wanted | None = None
        self._other_template = MUSIC_TEMPLATE  # of the choice that is not on show
        self._generation = 0
        self._check_generation = 0
        self._template_error: str | None = None
        self._busy = False

        self._build()
        self._check_timer = QTimer(self)
        self._check_timer.setSingleShot(True)
        self._check_timer.setInterval(CHECK_DELAY_MS)
        self._check_timer.timeout.connect(self.check_template)
        self.target_edit.textChanged.connect(self._inputs_changed)
        self.template_edit.textChanged.connect(self._template_changed)
        self.music_radio.toggled.connect(self._choice_changed)
        self.untagged_box.toggled.connect(lambda _on: self._inputs_changed())
        worker.busy_changed.connect(self._update_buttons)
        self._update_buttons()

    # --- building ---

    def _build(self) -> None:
        self.target_edit = QLineEdit()
        self.target_edit.setObjectName("organizeTarget")
        self.target_edit.setPlaceholderText(tr("The folder the files are moved into"))
        # Paths and templates are code: a right-to-left layout would mirror their braces.
        self.target_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.choose_button = QPushButton(tr("Choose…"))
        self.choose_button.setObjectName("organizeChoose")
        self.choose_button.clicked.connect(self.choose_target)

        self.pictures_radio = QRadioButton(tr("Photos and videos"))
        self.pictures_radio.setObjectName("organizePictures")
        self.pictures_radio.setToolTip(tr("Into folders by their dates."))
        self.pictures_radio.setChecked(True)
        self.music_radio = QRadioButton(tr("Music"))
        self.music_radio.setObjectName("organizeMusic")
        self.music_radio.setToolTip(tr("Into folders by the tags: artist, album, title."))
        self.untagged_box = QCheckBox(
            tr("Also move files without artist, album and title (voice notes, recordings)")
        )
        self.untagged_box.setObjectName("organizeUntagged")
        self.untagged_box.hide()

        self.template_edit = QLineEdit(ORGANIZE_TEMPLATE)
        self.template_edit.setObjectName("organizeTemplate")
        self.template_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.default_button = QPushButton(tr("Default template"))
        self.default_button.setObjectName("organizeDefault")
        self.default_button.clicked.connect(self.use_default_template)
        self.template_status = QLabel(tr("The template is valid."))
        self.template_status.setObjectName("organizeTemplateStatus")
        self.template_status.setWordWrap(True)
        self.hint = QLabel(tr("Fields you can use: {fields}", fields=TEMPLATE_FIELDS))
        self.hint.setObjectName("organizeTemplateHint")
        self.hint.setWordWrap(True)

        self.preview_button = QPushButton(tr("Preview"))
        self.preview_button.setObjectName("organizePreview")
        self.preview_button.clicked.connect(self.preview)
        self.run_button = QPushButton(tr("Organize…"))
        self.run_button.setObjectName("organizeRun")
        self.run_button.clicked.connect(self.organize)

        self.summary = WrapLabel(tr("Choose a folder, then press Preview. Nothing changes yet."))
        self.summary.setObjectName("organizeSummary")

        self.model = PlanModel()
        self.table = QTableView()
        self.table.setObjectName("organizeTable")
        self.table.setModel(self.model)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setWordWrap(False)  # a wrapped path shows its drive and nothing else
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        # The two paths are what a person reads: they share what the other columns leave.
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column in (SOURCE, DESTINATION):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        for column in (DATE, DATE_SOURCE):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.resizeSection(NOTES, 150)
        self.more_label = QLabel("")
        self.more_label.setObjectName("organizeMore")
        self.more_label.setWordWrap(True)
        self.leftovers = WrapLabel()
        self.leftovers.setObjectName("organizeLeftovers")
        self.leftovers.hide()
        self.left_out = QPlainTextEdit()
        self.left_out.setObjectName("organizeLeftOut")
        self.left_out.setReadOnly(True)
        self.left_out.setMaximumHeight(90)
        self.result = QPlainTextEdit()
        self.result.setObjectName("organizeResult")
        self.result.setReadOnly(True)
        self.result.setMaximumHeight(110)
        self.result.hide()

        choice_row = FlowLayout()
        choice_row.addWidget(self.pictures_radio)
        choice_row.addWidget(self.music_radio)
        choice_row.addWidget(self.untagged_box)
        target_row = QHBoxLayout()
        target_row.addWidget(QLabel(tr("Folder:")))
        target_row.addWidget(self.target_edit, 1)
        target_row.addWidget(self.choose_button)
        template_row = QHBoxLayout()
        template_row.addWidget(QLabel(tr("Template:")))
        template_row.addWidget(self.template_edit, 1)
        template_row.addWidget(self.default_button)
        buttons = QHBoxLayout()
        buttons.addWidget(self.preview_button)
        buttons.addWidget(self.run_button)
        buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addLayout(choice_row)
        layout.addLayout(target_row)
        layout.addLayout(template_row)
        layout.addWidget(self.template_status)
        layout.addWidget(self.hint)
        layout.addLayout(buttons)
        layout.addWidget(self.summary)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.more_label)
        layout.addWidget(self.leftovers)
        layout.addWidget(self.left_out)
        layout.addWidget(self.result)

    # --- inputs ---

    @property
    def target(self) -> str:
        return self.target_edit.text().strip()

    @property
    def template(self) -> str:
        return self.template_edit.text()

    @property
    def music(self) -> bool:
        """True when music is organized, by its tags; else photos and videos, by dates."""
        return self.music_radio.isChecked()

    @property
    def wanted(self) -> Wanted:
        untagged = self.music and self.untagged_box.isChecked()
        return Wanted(self.target, self.template, self.music, untagged)

    def _choice_changed(self, music: bool) -> None:
        """Each choice keeps its own template, as typed."""
        shown, self._other_template = self._other_template, self.template
        self.untagged_box.setVisible(music)
        self.hint.setText(
            tr("Fields you can use: {fields}", fields=MUSIC_FIELDS if music else TEMPLATE_FIELDS)
        )
        for column in (DATE, DATE_SOURCE):
            self.table.setColumnHidden(column, music)  # music is not filed by a date
        self.template_edit.setText(shown)
        self._inputs_changed()

    def choose_target(self) -> None:
        chosen = self.choose_folder(self)
        if chosen:
            self.target_edit.setText(chosen)

    def use_default_template(self) -> None:
        self.template_edit.setText(MUSIC_TEMPLATE if self.music else ORGANIZE_TEMPLATE)

    def _inputs_changed(self, _text: str = "") -> None:
        """Another folder, template or choice makes the table on show out of date: it is
        dropped, and so is one still on its way."""
        if self._planned_for is not None and self._planned_for != self.wanted:
            self._clear_preview(tr("What to organize has changed. Press Preview again."))
        self._update_buttons()

    def _template_changed(self, _text: str) -> None:
        self._template_error = None
        self.template_status.setText(tr("Checking the template…"))
        self._check_timer.start()
        self._inputs_changed()

    def check_template(self) -> None:
        """Ask the library whether the template parses; the answer says why when it does not."""
        self._check_generation += 1
        generation = self._check_generation
        template = self.template
        self.worker.submit(
            tr("Checking the template"),
            partial(check_template, template=template),
            on_done=partial(self._template_checked, generation, template),
            on_error=lambda _error: None,
            quiet=True,
        )

    def _template_checked(self, generation: int, template: str, problem: object) -> None:
        if generation != self._check_generation or template != self.template:
            return
        self._template_error = problem if isinstance(problem, str) else None
        if self._template_error is None:
            self.template_status.setText(tr("The template is valid."))
        else:
            self.template_status.setText(
                tr(
                    "The template cannot be used: {reason}",
                    reason=library_text(self._template_error),
                )
            )
        self._update_buttons()

    # --- preview ---

    def can_preview(self) -> bool:
        return (
            bool(self.target)
            and bool(self.template.strip())
            and self._template_error is None
            and not self.worker.busy
            and not self._busy
        )

    def preview(self) -> None:
        """Make the plan as a job and show it in the table. Nothing changes on disk."""
        if not self.can_preview():
            return
        wanted = self.wanted
        self._clear_preview(tr("Reading what would move…"))  # also makes a new generation
        self._planned_for = wanted
        generation = self._generation
        self.result.hide()

        def work(library: Library, job: JobContext) -> tuple[OrganizePlanInfo, int, str | None]:
            plan = wanted.plan(library, job)
            unread = any(refusal.code == TAGS_UNREAD for refusal in plan.refused)
            # The folders are counted here, as many files would hold up the window.
            return plan, folder_count(plan.moves), ffmpeg_problem() if unread else None

        self.worker.submit(
            tr("Planning where the files would go"),
            work,
            on_done=partial(self._planned, generation),
            on_error=partial(self._plan_failed, generation),
            quiet=False,
        )
        self._update_buttons()

    def _planned(self, generation: int, answer: object) -> None:
        if generation != self._generation or not isinstance(answer, tuple):
            return
        plan, folders, problem = answer
        if not isinstance(plan, OrganizePlanInfo):
            return
        self.plan = plan
        moves = plan.moves
        self.model.set_files(moves)
        why = [] if problem is None else [no_ffmpeg_text(problem, SIMILAR_AUDIO)]
        self.summary.setText("\n".join([plan_summary(plan, folders), *why]))
        self.leftovers.setText(leftovers_text(plan))
        self.leftovers.setToolTip("\n".join(isolate_in_rtl(f) for f in plan.leftovers[:40]))
        self.leftovers.setVisible(bool(plan.leftovers))
        hidden = len(moves) - self.model.rowCount()
        self.more_label.setText(
            tr(
                "The table shows the first {shown} {shown:move|moves}; {count} more "
                "{count:is|are} not shown and will move as well.",
                shown=self.model.limit,
                count=hidden,
            )
            if hidden > 0
            else ""
        )
        self.left_out.setPlainText(left_out_text(plan, LEFT_OUT_LINES))
        self.left_out.setVisible(bool(plan.in_place or plan.refused))
        self._update_buttons()
        self.previewed.emit()

    def _plan_failed(self, generation: int, error: BaseException) -> None:
        if generation == self._generation:
            self._clear_preview(describe_error(error))
            self._update_buttons()

    def _clear_preview(self, message: str) -> None:
        self._generation += 1  # a plan still on its way is not wanted any more
        self.plan = None
        self._planned_for = None
        self.model.set_files(())
        self.summary.setText(message)
        self.more_label.setText("")
        self.left_out.setPlainText("")
        self.left_out.hide()
        self.leftovers.hide()

    # --- organizing ---

    def can_organize(self) -> bool:
        return (
            self.plan is not None
            and bool(self.plan.moves)
            and self._planned_for == self.wanted
            and not self.worker.busy
            and not self._busy
        )

    def organize(self) -> None:
        """Ask, then move the files as a job. Answering no changes nothing."""
        plan, wanted = self.plan, self._planned_for
        if plan is None or wanted is None or not self.can_organize():
            return
        if not self.confirm(self, confirmation_text(plan)):
            return
        self._busy = True
        self.summary.setText(tr("Moving the files…"))

        def work(library: Library, job: JobContext) -> tuple[OrganizePlanInfo, OrganizeInfo]:
            let_go_of_files()  # Windows moves no file that is still being played or read
            return wanted.organize(library, job)

        self.worker.submit(
            tr("Organizing the files"),
            work,
            on_done=partial(self._organized, str(plan.target)),
            on_error=self._organize_failed,
            quiet=False,
        )
        self._update_buttons()

    def _organized(self, folder: str, answer: object) -> None:
        self._busy = False
        if isinstance(answer, tuple) and len(answer) == 2 and isinstance(answer[1], OrganizeInfo):
            info = answer[1]
            self._show_result(describe_result(info, folder))
            self.organized.emit(info)
        self._clear_preview("")  # the files moved: the old table no longer says what is where
        self._update_buttons()

    def _organize_failed(self, error: BaseException) -> None:
        self._busy = False
        self._show_result(tr("Nothing was moved: {error}", error=describe_error(error)))
        self._clear_preview("")
        self._update_buttons()

    def _show_result(self, text: str) -> None:
        self.result.setPlainText(text)
        self.result.show()

    # --- buttons ---

    def refresh(self) -> None:
        """The window calls this when the page is shown or a job finished: nothing to read."""
        self._update_buttons()

    def _update_buttons(self, _busy: bool | None = None) -> None:
        self.preview_button.setEnabled(self.can_preview())
        self.run_button.setEnabled(self.can_organize())
