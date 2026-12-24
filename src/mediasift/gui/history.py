"""Past removal and undo sessions, with the undo button.

Nothing is deleted directly: removed files go to the quarantine folder or the Recycle Bin /
Trash, every action is logged, and every removal can be undone. This page lists that log,
newest first, shows the details of one session and brings a removal back. The wording
follows the command line (``mediasift history`` and ``mediasift undo``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import (
    ATTENTION,
    DONE,
    FAILED,
    SKIPPED,
    JobContext,
    Library,
    SessionInfo,
    UndoInfo,
)
from mediasift.gui.common import describe_error, human_size, when
from mediasift.gui.i18n import isolate_in_rtl, tr
from mediasift.gui.waveforms import let_go_of_files
from mediasift.gui.worker import LibraryWorker

Confirmer = Callable[[QWidget, str], bool]

HISTORY_LIMIT = 200
COLUMNS = 7
WHAT = 1
_UNDONE_STATES = ("undone",)
_NOT_FINISHED = ("planned", "running")
_PROBLEM_COUNTS = (SKIPPED, FAILED, ATTENTION)


def ask_to_confirm(parent: QWidget, text: str) -> bool:
    """The system's yes/no question. Tests replace it."""
    answer = QMessageBox.question(
        parent,
        tr("Bring the files back"),
        text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes


def _counts(session: SessionInfo) -> Mapping[str, object]:
    counts = session.summary.get("counts", {})
    return counts if isinstance(counts, Mapping) else {}


def _number(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def files_done(session: SessionInfo) -> int:
    """How many files the session moved or restored."""
    return _number(_counts(session).get(DONE))


def problem_count(session: SessionInfo) -> int:
    """Files the session skipped, failed on or left for a person to look at."""
    counts = _counts(session)
    return sum(_number(counts.get(key)) for key in _PROBLEM_COUNTS)


def bytes_freed(session: SessionInfo) -> int:
    return _number(session.summary.get("bytes_freed"))


def _place(session: SessionInfo) -> str:
    backend = session.summary.get("backend")
    if backend == "quarantine":
        return tr("the quarantine folder")
    if backend == "recycle_bin":
        return tr("the Recycle Bin")
    if backend == "trash":
        return tr("the Trash")
    return tr("where they were put")


def what_it_was(session: SessionInfo) -> str:
    """What the session did, in words."""
    if session.kind == "undo":
        return tr("Undo of session {number}", number=session.summary.get("undo_of", "?"))
    if session.kind == "retag":
        return tr("Tags fixed")
    if session.kind == "organize" and session.summary.get("music"):
        return tr("Music organized into {folder}", folder=session.summary.get("target", "?"))
    if session.kind == "organize":
        return tr("Organizing into {folder}", folder=session.summary.get("target", "?"))
    if session.kind == "import":
        return tr("Importing from {source}", source=session.summary.get("source", "?"))
    backend = session.summary.get("backend")
    if backend == "quarantine":
        return tr("Removal to the quarantine folder")
    if backend == "recycle_bin":
        return tr("Removal to the Recycle Bin")
    if backend == "trash":
        return tr("Removal to the Trash")
    return tr("Removal")


def state_title(state: str) -> str:
    """A session state in words."""
    titles = {
        "planned": tr("Planned"),
        "running": tr("Running"),
        "done": tr("Done"),
        "partial": tr("Partly done"),
        "cancelled": tr("Cancelled"),
        "failed": tr("Failed"),
        "undone": tr("Undone"),
        "partially_undone": tr("Partly undone"),
    }
    return titles.get(state, state)


def why_not_undoable(session: SessionInfo, busy: bool) -> str | None:
    """The reason the session cannot be undone now, or None when it can."""
    if session.kind == "undo":
        return tr("An undo cannot be undone. Remove the files again instead.")
    if session.state in _UNDONE_STATES:
        return tr("This session was undone already.")
    if session.state in _NOT_FINISHED:
        return tr("This session has not finished.")
    if session.state == "failed" or (
        session.state != "partially_undone" and files_done(session) == 0
    ):
        return tr("Nothing was moved in this session, so there is nothing to bring back.")
    if busy:
        return tr("Wait for the running job to finish.")
    return None


def organize_confirmation_text(session: SessionInfo) -> str:
    """The question before undoing organizing: the files go back to where they were."""
    if session.state == "partially_undone":
        return tr(
            "Put back the files of session {number} that are still where organizing moved "
            "them? They go back to the folders they were in before. A file whose place is "
            "taken now comes back beside it with a new name; nothing is overwritten.",
            number=session.id,
        )
    return tr(
        "Put back {count} {count:file|files} of session {number} where {count:it "
        "was|they were} before organizing? A file whose place is taken now comes "
        "back beside it with a new name; nothing is overwritten.",
        count=files_done(session),
        number=session.id,
    )


def import_confirmation_text(session: SessionInfo) -> str:
    """The question before undoing an import: the copies go to the quarantine, the source stays."""
    if session.state == "partially_undone":
        return tr(
            "Take back the imported copies of session {number} that are still there? They go "
            "to the quarantine folder of the folder they were copied into. The source you "
            "imported from is not touched.",
            number=session.id,
        )
    return tr(
        "Take back {count} imported {count:file|files} of session {number}? The "
        "{count:copy goes|copies go} to the quarantine folder of the folder "
        "{count:it was|they were} copied into. The source you imported from is not "
        "touched.",
        count=files_done(session),
        number=session.id,
    )


def retag_confirmation_text(session: SessionInfo) -> str:
    """The question before undoing fixed tags: the originals come back in place of the copies."""
    if session.state == "partially_undone":
        return tr(
            "Bring back the originals of session {number} that are still in the quarantine "
            "folder? They take their places again, with the tags they had. The files with the "
            "fixed tags go to the quarantine folder; nothing is overwritten or deleted.",
            number=session.id,
        )
    return tr(
        "Bring back the {count:original|originals} of {count} {count:file|files} of "
        "session {number}, with the tags {count:it|they} had before? The "
        "{count:file|files} with the fixed tags {count:goes|go} to the quarantine "
        "folder; nothing is overwritten or deleted.",
        count=files_done(session),
        number=session.id,
    )


def confirmation_text(session: SessionInfo) -> str:
    """The question before an undo: how many files come back, and where to."""
    if session.kind == "retag":
        return retag_confirmation_text(session)
    if session.kind == "organize":
        return organize_confirmation_text(session)
    if session.kind == "import":
        return import_confirmation_text(session)
    place = _place(session)
    if session.state == "partially_undone":
        return tr(
            "Bring back the files of session {number} that are still in {place}? "
            "They go back to the folders they were removed from. A file whose place is "
            "taken now comes back beside it with a new name; nothing is overwritten.",
            number=session.id,
            place=place,
        )
    return tr(
        "Bring back {count} {count:file|files} of session {number} from {place}? "
        "{count:It goes|They go} back to the {count:folder it was|folders they were} "
        "removed from. A file whose place is taken now comes back beside it with a "
        "new name; nothing is overwritten.",
        count=files_done(session),
        number=session.id,
        place=place,
    )


def undone_kind(session: SessionInfo, sessions: Sequence[SessionInfo]) -> str | None:
    """The kind of the session that ``session`` undid, when it is among ``sessions``."""
    number = session.summary.get("undo_of")
    return next((other.kind for other in sessions if other.id == number), None)


def describe_session(session: SessionInfo, undone: str | None = None) -> str:
    """The summary and problems of a session as lines of text. ``undone``: the kind of the
    session it undid, for an undo."""
    lines = [
        tr("Session {number}: {what}", number=session.id, what=what_it_was(session)),
        tr("State: {state}", state=state_title(session.state)),
        tr("Started: {time}", time=when(session.created_at)),
        tr("Finished: {time}", time=when(session.finished_at)),
    ]
    if session.kind == "remove":
        lines.append(tr("Files moved: {count}", count=files_done(session)))
        lines.append(tr("Space freed: {size}", size=human_size(bytes_freed(session))))
    elif session.kind == "organize":
        lines.append(tr("Files moved: {count}", count=files_done(session)))
        lines.append(tr("Template: {template}", template=session.summary.get("template", "?")))
    elif session.kind == "import":
        lines.append(tr("Files copied: {count}", count=files_done(session)))
        lines.append(tr("Copied into: {folder}", folder=session.summary.get("target", "?")))
        lines.append(tr("Template: {template}", template=session.summary.get("template", "?")))
    elif session.kind == "retag":
        lines.append(tr("Files whose tags were fixed: {count}", count=files_done(session)))
        lines.append(tr("The originals are in the quarantine folder."))
    elif undone == "retag":
        lines.append(tr("Files with their old tags again: {count}", count=files_done(session)))
    else:
        lines.append(tr("Files restored: {count}", count=files_done(session)))
    if session.kind in ("import", "retag") and session.summary.get("stopped"):
        lines.append(tr("Stopped: {reason}", reason=session.summary["stopped"]))
    counts = _counts(session)
    for key, text in (
        (SKIPPED, tr("Left alone: {count}")),
        (FAILED, tr("Failed: {count}")),
        (ATTENTION, tr("Need your attention: {count}")),
    ):
        if _number(counts.get(key)):
            lines.append(text.format(count=_number(counts[key])))
    if not problem_count(session):
        lines.append(tr("No problems."))
    return "\n".join(lines)


def describe_undo(info: UndoInfo) -> str:
    """The outcome of an undo, worded like ``mediasift undo``."""
    done, total, number = info.count(DONE), len(info.results), info.undone_session
    if info.undone_kind == "retag":
        first = tr(
            "The old tags are back in {done} of {total} {total:file|files} of session {number}.",
            done=done,
            total=total,
            number=number,
        )
    else:
        first = tr(
            "Restored {done} of {total} {total:file|files} of session {number}.",
            done=done,
            total=total,
            number=number,
        )
    lines = [first]
    for path in info.renamed:
        lines.append(
            tr("Came back beside the file now at its place, as {path}", path=path),
        )
    attention = info.count(ATTENTION)
    if attention:
        lines.append(
            tr(
                "{count} {count:file|files} {count:needs|need} your attention; "
                "nothing was changed for {count:it|them}.",
                count=attention,
            )
        )
    problems = [r for r in info.results if r.state != DONE and r.message]
    if problems or info.problems:
        lines.append(tr("Problems:"))
        lines.extend(
            "  " + tr("{subject}: {detail}", subject=r.path, detail=r.message) for r in problems
        )
        lines.extend(f"  {problem}" for problem in info.problems if problem)
    else:
        lines.append(tr("No problems."))
    return "\n".join(lines)


class HistoryPage(QWidget):
    """The operation log, newest first, with the details of one session and Undo."""

    refreshed = Signal()  # the list shows what the library holds now

    def __init__(self, worker: LibraryWorker, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("historyPage")
        self.worker = worker
        self.confirm: Confirmer = ask_to_confirm
        self.sessions: tuple[SessionInfo, ...] = ()
        self._outcomes: dict[int, str] = {}
        self._wanted: int | None = None

        self.empty_label = QLabel(tr("Nothing has been removed yet."))
        self.empty_label.setObjectName("historyEmpty")
        self.empty_label.setWordWrap(True)

        self.table = QTableWidget(0, COLUMNS)
        self.table.setObjectName("sessionTable")
        self.table.setHorizontalHeaderLabels(
            [
                tr("Session"),
                tr("What"),
                tr("State"),
                tr("When"),
                tr("Files"),
                tr("Space freed"),
                tr("Problems"),
            ]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setWordWrap(False)  # a wrapped path shows its drive and nothing else
        # The numbers need little room; "What" is a sentence and gets all that is left.
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(WHAT, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._selected)

        self.details = QPlainTextEdit()
        self.details.setObjectName("sessionDetails")
        self.details.setReadOnly(True)
        self.undo_button = QPushButton(tr("Undo"))
        self.undo_button.setObjectName("undoButton")
        self.undo_button.setEnabled(False)
        self.undo_button.clicked.connect(self.undo)

        buttons = QHBoxLayout()
        buttons.addWidget(self.undo_button)
        buttons.addStretch(1)
        lower = QWidget()
        lower_layout = QVBoxLayout(lower)
        lower_layout.setContentsMargins(0, 0, 0, 0)
        lower_layout.addWidget(QLabel(tr("Details")))
        lower_layout.addWidget(self.details)
        lower_layout.addLayout(buttons)
        self._splitter = QSplitter(Qt.Orientation.Vertical)
        self._splitter.addWidget(self.table)
        self._splitter.addWidget(lower)

        layout = QVBoxLayout(self)
        layout.addWidget(self.empty_label)
        layout.addWidget(self._splitter)
        self._show_content(False)
        worker.busy_changed.connect(self._update_button)

    # --- reading ---

    def refresh(self) -> None:
        def work(library: Library, _job: JobContext) -> tuple[SessionInfo, ...]:
            return library.history(HISTORY_LIMIT)

        self.worker.submit(tr("Reading the history"), work, on_done=self._show, quiet=True)

    def selected_session(self) -> SessionInfo | None:
        """The session whose row is selected."""
        row = self.table.currentRow()
        if 0 <= row < len(self.sessions) and self.table.item(row, 0) is not None:
            return self.sessions[row]
        return None

    def _show(self, sessions: object) -> None:
        if not isinstance(sessions, tuple):
            return
        wanted, self._wanted = self._wanted, None
        known = max((s.id for s in self.sessions), default=0)
        current = self.selected_session()
        self.sessions = tuple(s for s in sessions if isinstance(s, SessionInfo))
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.sessions))
        for row, session in enumerate(self.sessions):
            self._fill_row(row, session)
        self.table.blockSignals(False)
        self._show_content(bool(self.sessions))
        ids = [s.id for s in self.sessions]
        if ids:
            if wanted is None:  # Undo is for what was done last
                newest = max(ids)
                wanted = newest if current is None or newest > known else current.id
            self.table.setCurrentCell(ids.index(wanted) if wanted in ids else 0, 0)
        self._selected()
        self.refreshed.emit()

    def _fill_row(self, row: int, session: SessionInfo) -> None:
        freed = human_size(bytes_freed(session)) if session.kind == "remove" else "—"
        values = (
            str(session.id),
            what_it_was(session),
            state_title(session.state),
            when(session.created_at),
            str(files_done(session)),
            freed,
            str(problem_count(session)),
        )
        for column, value in enumerate(values):
            # Numbers, times and sizes stand alone in a cell: kept whole right to left.
            self.table.setItem(row, column, QTableWidgetItem(isolate_in_rtl(value)))

    def _show_content(self, has_sessions: bool) -> None:
        self.empty_label.setVisible(not has_sessions)
        self._splitter.setVisible(has_sessions)

    # --- details and the button ---

    def _selected(self) -> None:
        session = self.selected_session()
        if session is None:
            self.details.setPlainText("")
        else:
            text = describe_session(session, undone_kind(session, self.sessions))
            outcome = self._outcomes.get(session.id)
            self.details.setPlainText(text if outcome is None else f"{text}\n\n{outcome}")
        self._update_button()

    def _update_button(self, _busy: bool | None = None) -> None:
        session = self.selected_session()
        reason = (
            tr("Select a session first.")
            if session is None
            else why_not_undoable(session, self.worker.busy)
        )
        self.undo_button.setEnabled(reason is None)
        self.undo_button.setToolTip(reason or tr("Bring the files of this session back."))

    # --- undo ---

    def undo(self) -> None:
        """Ask, then bring the selected removal back as a job."""
        session = self.selected_session()
        if session is None or why_not_undoable(session, self.worker.busy) is not None:
            return
        if not self.confirm(self, confirmation_text(session)):
            return
        number = session.id

        def work(library: Library, job: JobContext) -> UndoInfo:
            let_go_of_files()  # Windows moves no file that is still being played or read
            return library.undo(number, job)

        self.worker.submit(
            tr("Bringing back the files of session {number}", number=number),
            work,
            on_done=self._undone,
            on_error=lambda error: self._undo_failed(number, error),
            quiet=False,
        )

    def _undone(self, info: object) -> None:
        if isinstance(info, UndoInfo):
            text = describe_undo(info)
            self._outcomes[info.session_id] = text
            self._outcomes[info.undone_session] = text
            self._wanted = info.session_id
        self.refresh()

    def _undo_failed(self, number: int, error: BaseException) -> None:
        self._outcomes[number] = tr(
            "Nothing was brought back: {error}", error=describe_error(error)
        )
        self._wanted = number
        self.refresh()
