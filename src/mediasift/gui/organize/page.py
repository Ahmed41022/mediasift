"""The Organize page: pick a folder and a template, preview every move, then move the files.

Nothing changes on disk until the person has seen the table and said yes. The plan is made
by a job on the library worker and comes back whole; the table shows the first few thousand
rows and says how many are left. Moving is a job too, and its result tells where to find
Undo (the History page), since every move is logged first.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import (
    ORGANIZE_TEMPLATE,
    ConfigError,
    JobContext,
    Library,
    OrganizeInfo,
    OrganizePlanInfo,
)
from mediasift.gui.common import describe_error
from mediasift.gui.i18n import tr
from mediasift.gui.organize.model import COLUMNS, PlanModel
from mediasift.gui.organize.text import (
    TEMPLATE_FIELDS,
    confirmation_text,
    describe_result,
    left_out_text,
    plan_summary,
)
from mediasift.gui.worker import LibraryWorker

FolderChooser = Callable[[QWidget], str | None]
Confirmer = Callable[[QWidget, str], bool]

CHECK_DELAY_MS = 300
LEFT_OUT_LINES = 200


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


def check_template(library: Library, _job: JobContext, template: str) -> str | None:
    """The parser's message when ``template`` cannot be used, None when it can.

    The library parses the template before it looks at anything else, so planning for no
    folders at all (``roots=[]``) answers the question and does nothing more. A target that
    is not usable is not the template's fault and says nothing about it.
    """
    try:
        library.organize_plan(Path(), template, roots=[])
    except ConfigError as error:
        return str(error)
    except Exception:  # noqa: BLE001 - the target and the library are not what is asked here
        return None
    return None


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
        self._planned_for: tuple[str, str] | None = None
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

        self.template_edit = QLineEdit(ORGANIZE_TEMPLATE)
        self.template_edit.setObjectName("organizeTemplate")
        self.template_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.default_button = QPushButton(tr("Default template"))
        self.default_button.setObjectName("organizeDefault")
        self.default_button.clicked.connect(self.use_default_template)
        self.template_status = QLabel(tr("The template is valid."))
        self.template_status.setObjectName("organizeTemplateStatus")
        self.template_status.setWordWrap(True)
        hint = QLabel(tr("Fields you can use: {fields}", fields=TEMPLATE_FIELDS))
        hint.setObjectName("organizeTemplateHint")
        hint.setWordWrap(True)

        self.preview_button = QPushButton(tr("Preview"))
        self.preview_button.setObjectName("organizePreview")
        self.preview_button.clicked.connect(self.preview)
        self.run_button = QPushButton(tr("Organize…"))
        self.run_button.setObjectName("organizeRun")
        self.run_button.clicked.connect(self.organize)

        self.summary = QLabel(tr("Choose a folder, then press Preview. Nothing changes yet."))
        self.summary.setObjectName("organizeSummary")
        self.summary.setWordWrap(True)

        self.model = PlanModel()
        self.table = QTableView()
        self.table.setObjectName("organizeTable")
        self.table.setModel(self.model)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for column in range(COLUMNS):
            header.resizeSection(column, 220 if column < 2 else 140)
        self.more_label = QLabel("")
        self.more_label.setObjectName("organizeMore")
        self.more_label.setWordWrap(True)
        self.left_out = QPlainTextEdit()
        self.left_out.setObjectName("organizeLeftOut")
        self.left_out.setReadOnly(True)
        self.left_out.setMaximumHeight(90)
        self.result = QPlainTextEdit()
        self.result.setObjectName("organizeResult")
        self.result.setReadOnly(True)
        self.result.setMaximumHeight(110)
        self.result.hide()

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
        layout.addLayout(target_row)
        layout.addLayout(template_row)
        layout.addWidget(self.template_status)
        layout.addWidget(hint)
        layout.addLayout(buttons)
        layout.addWidget(self.summary)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.more_label)
        layout.addWidget(self.left_out)
        layout.addWidget(self.result)

    # --- inputs ---

    @property
    def target(self) -> str:
        return self.target_edit.text().strip()

    @property
    def template(self) -> str:
        return self.template_edit.text()

    def choose_target(self) -> None:
        chosen = self.choose_folder(self)
        if chosen:
            self.target_edit.setText(chosen)

    def use_default_template(self) -> None:
        self.template_edit.setText(ORGANIZE_TEMPLATE)

    def _inputs_changed(self, _text: str = "") -> None:
        """Another folder or template makes the table on show out of date: it is dropped."""
        if self.plan is not None and self._planned_for != (self.target, self.template):
            self._clear_preview(tr("The folder or the template changed. Press Preview again."))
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
                tr("The template cannot be used: {reason}", reason=self._template_error)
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
        target, template = self.target, self.template
        self._clear_preview(tr("Reading what would move…"))  # also makes a new generation
        generation = self._generation
        self.result.hide()

        def work(library: Library, job: JobContext) -> OrganizePlanInfo:
            return library.organize_plan(target, template, None, None, job)

        self.worker.submit(
            tr("Planning where the files would go"),
            work,
            on_done=partial(self._planned, generation, target, template),
            on_error=partial(self._plan_failed, generation),
            quiet=False,
        )
        self._update_buttons()

    def _planned(self, generation: int, target: str, template: str, plan: object) -> None:
        if generation != self._generation or not isinstance(plan, OrganizePlanInfo):
            return
        self.plan = plan
        self._planned_for = (target, template)
        moves = plan.moves
        self.model.set_files(moves)
        self.summary.setText(plan_summary(plan))
        hidden = len(moves) - self.model.rowCount()
        self.more_label.setText(
            tr(
                "The table shows the first {shown} moves; {count} more are not shown and "
                "will move as well.",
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

    # --- organizing ---

    def can_organize(self) -> bool:
        return (
            self.plan is not None
            and bool(self.plan.moves)
            and self._planned_for == (self.target, self.template)
            and not self.worker.busy
            and not self._busy
        )

    def organize(self) -> None:
        """Ask, then move the files as a job. Answering no changes nothing."""
        plan, planned_for = self.plan, self._planned_for
        if plan is None or planned_for is None or not self.can_organize():
            return
        if not self.confirm(self, confirmation_text(plan)):
            return
        target, template = planned_for
        self._busy = True
        self.summary.setText(tr("Moving the files…"))

        def work(library: Library, job: JobContext) -> tuple[OrganizePlanInfo, OrganizeInfo]:
            return library.organize(target, template, None, None, job)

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
