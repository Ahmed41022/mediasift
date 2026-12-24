"""One kind of group to review: the list beside the comparison, by keyboard.

``ReviewPage(worker, kind)`` keeps ``refresh()`` from 4.1. Keys work whichever child of the
page has the focus, except in text fields (nothing here steals typing) and Space on a
button (which presses it):

- Left / Right: the previous / next file of the group (reversed in a right-to-left layout);
  of a large group ``SHOWN_FILES`` are shown at a time, and these keys go on to the others;
- K: keep this file and mark the others "remove"; Shift+K: keep it and leave the others;
- R: mark this file "remove"; U: back to undecided;
- Down, J or Space: the next group; Up or F: the previous one. Down and Up are the list's
  own keys too, so they are handled once, here, and still page forward;
- W: why each file of the group is kept, removed or left open (``compare.why``); W again or
  Escape goes back;
- Ctrl+Z undoes the last decision made on this page, Ctrl+Shift+Z or Ctrl+Y redoes it.

On the pages of videos (``VIDEO_KINDS``) the files play side by side (``VideoCompareView``)
and Space plays or pauses them instead; Down and J still go to the next group. Every page
has a Find button that runs the search of its kind as a job, as the Overview's buttons do.

Decisions are the user's own and always win over suggestions. They run one after the other
on the worker, each reading the group afresh, so quick key presses can never act on a stale
picture of it. A decision that would leave a group with nothing kept is refused at once.

Applying shows a preview inside the page (a dry run), asks, runs as a job and reports what
moved and what was left alone. Nothing is deleted: files go to the quarantine folder or the
Recycle Bin / Trash, and every move can be undone from the History page.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSplitter,
    QStackedLayout,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import (
    ATTENTION,
    AUDIO_TAGS,
    DONE,
    FAILED,
    SKIPPED,
    ApplyInfo,
    AudioSummary,
    ClipSummary,
    FileExplanation,
    GroupInfo,
    JobContext,
    Library,
    LibraryBusy,
    LibraryError,
    MediaSiftError,
    PlanFile,
    PlanInfo,
    SuggestInfo,
    VideoSummary,
    choices_to_keep_only,
    leaves_nothing,
)
from mediasift.gui.common import (
    SOUND_KINDS,
    VIDEO_KINDS,
    WARNING_STYLE,
    centre_first,
    describe_error,
    find_button_text,
    find_label,
    find_work,
    human_size,
    no_ffmpeg_text,
    one_search_text,
)
from mediasift.gui.compare import AudioCompareView, CompareView, VideoCompareView
from mediasift.gui.compare.view import group_heading
from mediasift.gui.compare.why import WhyPanel, why_lines
from mediasift.gui.flow import FlowLayout, Notice, WrapLabel
from mediasift.gui.groups import GroupsPage
from mediasift.gui.i18n import tr
from mediasift.gui.reasons import reason_text
from mediasift.gui.waveforms import let_go_of_files
from mediasift.gui.worker import LibraryWorker

Confirmer = Callable[[QWidget, str], bool]

KEEP_ONLY = "keep_only"  # keep this file, remove the others
KEEP = "keep"  # keep this file, leave the others
REMOVE = "remove"
UNDECIDED = "undecided"

QUARANTINE = "quarantine"
TRASH = "trash"

HISTORY_DEPTH = 200  # how many decisions Ctrl+Z can take back
PREVIEW_FILES = 300  # files listed in the preview before "and N more"
SHOWN_FILES = 9
"""Files of a group shown side by side: as many as the number keys can name. A pane for each of
two thousand copies kept the window from answering for half a minute, and a screen has room for
about four."""

_TEXT_INPUTS = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)


def ask_to_confirm(parent: QWidget, text: str) -> bool:
    """The system's yes/no question. Tests replace it."""
    answer = QMessageBox.question(
        parent,
        tr("Move the files"),
        text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes


# --- decisions, as plain functions ------------------------------------------------------


def choices_for(mode: str, group: GroupInfo, file_id: int) -> dict[int, str]:
    """The decisions a key asks for, for ``file_id`` of ``group``."""
    if mode == KEEP_ONLY:
        return choices_to_keep_only(group, file_id)
    return {file_id: mode}


def refusal_text() -> str:
    return tr("Not done: every file of this group would be marked remove and none would be kept.")


@dataclass(frozen=True)
class Step:
    """A decision to take back or do again: the group as to put it, and as the step left it."""

    target: GroupInfo
    left: GroupInfo


@dataclass(frozen=True)
class Outcome:
    """What a decision or a restore did: the group now, and how it was before."""

    group: GroupInfo | None
    before: GroupInfo | None
    refused: str = ""


def group_now(library: Library, group_id: int) -> GroupInfo | None:
    """The group, or None when it is not shown any more: its files were moved or are gone, or
    another search has replaced it."""
    try:
        return library.group(group_id)
    except LibraryBusy:
        raise
    except LibraryError:
        return None


def gone_text() -> str:
    return tr(
        "That group is not shown any more, as its files were moved or changed, or are gone. "
        "Nothing was changed."
    )


def decide(library: Library, group_id: int, file_id: int, mode: str) -> Outcome:
    """Work for the worker: read the group, check the rule, write the user's decisions."""
    earlier = group_now(library, group_id)
    if earlier is None:
        return Outcome(None, None, gone_text())
    if all(m.file_id != file_id for m in earlier.members):
        return Outcome(None, None, tr("Not done: that file is no longer in the group."))
    choices = choices_for(mode, earlier, file_id)
    if leaves_nothing(earlier, choices):
        return Outcome(None, None, refusal_text())
    return Outcome(library.decide_many(group_id, choices), earlier)


def restore(library: Library, step: Step) -> Outcome:
    """Work for the worker: put a group back as ``step`` asks, suggestions included.

    Only when its decisions are still those the step left. Otherwise someone, such as a phone,
    has decided since; then nothing changes and the group comes back as it is, with the reason.
    Nothing changes either in a group that is not shown now: nobody could see it.
    """
    current = group_now(library, step.target.id)
    if current is None:
        return Outcome(None, None, gone_text())
    if _decisions(current) != _decisions(step.left):
        refused = tr(
            "The decisions of this group have changed since, perhaps on a phone. "
            "Nothing was changed."
        )
        return Outcome(current, current, refused)
    return Outcome(library.restore_decisions(step.target), current)


def _decisions(group: GroupInfo) -> dict[int, tuple[str | None, str | None]]:
    """What is decided about each file, and by whom."""
    return {m.file_id: (m.decision, m.decided_by) for m in group.members}


@dataclass(frozen=True)
class Tally:
    """How far the decisions of a kind go. Added and subtracted as single groups change."""

    groups: int = 0
    files: int = 0
    size: int = 0

    def __add__(self, other: Tally) -> Tally:
        return Tally(self.groups + other.groups, self.files + other.files, self.size + other.size)

    def __sub__(self, other: Tally) -> Tally:
        return Tally(self.groups - other.groups, self.files - other.files, self.size - other.size)


def tally_of(group: GroupInfo) -> Tally:
    """Decided (some file kept or removed), files to remove, space they would free.

    Each removed file counts at its own size (similar pictures differ in size). Another
    name of a hard link frees nothing, so it adds no space.
    """
    removed = [m for m in group.members if m.decision == REMOVE]
    decided = any(m.decision in (KEEP, REMOVE) for m in group.members)
    freed = sum(m.size for m in removed if m.hardlink_of is None)
    return Tally(int(decided), len(removed), freed)


def read_tally(kind: str) -> Callable[[Library, JobContext], Tally]:
    """The sum of ``tally_of`` over all groups, which the library adds up by itself."""

    def work(library: Library, _job: JobContext) -> Tally:
        found = library.decision_tally(kind)
        return Tally(found.groups, found.files, found.bytes)

    return work


# --- the texts of the apply panel -------------------------------------------------------


def place_text(backend: str) -> str:
    if backend == QUARANTINE:
        return tr("the quarantine folder")
    return tr("the Recycle Bin / Trash")  # the plan says "recycle_bin" or "trash"


def goes_with_text(item: PlanFile) -> str | None:
    """Why a file no decision asked to remove is in the plan: a Live Photo's movie goes with
    its photo. Another reason the library gives as it is; None for neither."""
    if item.goes_with is not None:
        return tr(
            "    goes with {name}: a Live Photo's movie moves with its photo",
            name=item.goes_with.name,
        )
    if item.reason:
        return f"    {reason_text(item.reason)}"
    return None


def describe_plan(plan: PlanInfo) -> str:
    """The files, where they would go and what is left alone, for the preview."""
    lines = []
    for item in plan.files[:PREVIEW_FILES]:
        if plan.backend == QUARANTINE:
            lines.append(
                tr("{path}\n    to {destination}", path=item.path, destination=item.destination)
            )
        else:  # the bin picks its own place; the plan's destination is only a stand-in
            lines.append(tr("{path}\n    to the Recycle Bin / Trash", path=item.path))
        if (why := goes_with_text(item)) is not None:
            lines.append(why)
    if len(plan.files) > PREVIEW_FILES:
        lines.append(
            tr("and {count} more {count:file|files}", count=len(plan.files) - PREVIEW_FILES)
        )
    if plan.refused_groups:
        lines.append("")
        lines.append(
            tr(
                "{count} {count:group is|groups are} left alone (see the warnings).",
                count=len(plan.refused_groups),
            )
        )
    if plan.warnings:
        lines.append("")
        lines.append(tr("Warnings:"))
        lines.extend(f"- {warning}" for warning in plan.warnings)
    return "\n".join(lines)


def plan_summary(plan: PlanInfo) -> str:
    if not plan.files:
        return tr("Nothing would move.")
    return tr(
        "{count} {count:file|files} in {groups} {groups:group|groups} would move to "
        "{place}, freeing {size}.",
        count=len(plan.files),
        groups=plan.groups,
        place=place_text(plan.backend),
        size=human_size(plan.bytes_freed),
    )


def confirmation_text(plan: PlanInfo) -> str:
    count, size = len(plan.files), human_size(plan.bytes_freed)
    if plan.backend != QUARANTINE:
        return tr(
            "Move {count} {count:file|files} ({size}) to the Recycle Bin / Trash? "
            "Nothing is deleted directly, and the History page can bring the "
            "{count:file|files} back.",
            count=count,
            size=size,
        )
    return tr(
        "Move {count} {count:file|files} ({size}) to the quarantine folder? Nothing "
        "is deleted, and the History page can bring the {count:file|files} back.",
        count=count,
        size=size,
    )


def result_state_title(state: str) -> str:
    """What happened to one file of an apply, in words."""
    titles = {
        DONE: tr("moved"),
        SKIPPED: tr("left alone"),
        FAILED: tr("failed"),
        ATTENTION: tr("needs your attention"),
    }
    return titles.get(state, state)


def describe_apply(info: ApplyInfo) -> str:
    """What moved, what was left alone and why, and how to bring it back."""
    moved = info.count(DONE)
    lines = [
        tr(
            "Moved {count} {count:file|files}, {size} freed.",
            count=moved,
            size=human_size(info.bytes_freed),
        )
    ]
    others = [r for r in info.results if r.state != DONE]
    if others:
        lines.append(
            tr(
                "{count} {count:file|files} {count:was left where it is|were left where they are}:",
                count=len(others),
            )
        )
        for result in others:
            state = result_state_title(result.state)
            lines.append(
                tr(
                    "- {path}: {state}, {reason}",
                    path=result.path,
                    state=state,
                    reason=result.message or result.code or state,
                )
            )
    lines.extend(info.problems)
    if info.session_id is not None and moved:
        lines.append(
            tr(
                "To bring the files back, open the History page and press Undo for "
                "session {number}.",
                number=info.session_id,
            )
        )
    return "\n".join(lines)


def describe_sounds_found(summary: AudioSummary) -> str:
    """What the one search of the sound files put on each of the three pages."""
    lines = [
        tr(
            "Among {files} sound {files:file|files}: {groups} {groups:group|groups} "
            "on Similar sounds, {voice} on Voice notes, {hints} on Same tags.",
            files=summary.files,
            groups=summary.groups,
            voice=summary.voice_groups,
            hints=summary.tag_groups,
        )
    ]
    if summary.unreadable:
        lines.append(tr("Sound files that could not be read: {count}", count=summary.unreadable))
    if summary.unavailable_reason is not None:
        lines.append(no_ffmpeg_text(summary.unavailable_reason, AUDIO_TAGS))
    return "\n".join(lines)


def describe_found(summary: object) -> str:
    """What a Find job found, in a sentence; for videos and sounds, also what could not be
    read."""
    if isinstance(summary, AudioSummary):
        return describe_sounds_found(summary)
    if isinstance(summary, VideoSummary):
        lines = [
            tr(
                "{groups} {groups:group|groups} of similar videos among {videos} "
                "{videos:video|videos} compared.",
                groups=summary.groups,
                videos=summary.videos,
            )
        ]
        if summary.sound_only:
            lines.append(
                tr(
                    "Matched by their sound only (look at them before deciding): {count}",
                    count=summary.sound_only,
                )
            )
    elif isinstance(summary, ClipSummary):
        lines = [
            tr(
                "{clips} {clips:clip|clips} found in {groups} longer "
                "{groups:video|videos}, among {videos} {videos:video|videos} "
                "compared.",
                clips=summary.clips,
                groups=summary.groups,
                videos=summary.videos,
            )
        ]
    else:
        groups = getattr(summary, "groups", None)
        return (
            tr("{count} {count:group|groups} found.", count=groups)
            if isinstance(groups, int)
            else ""
        )
    if summary.unreadable:
        lines.append(tr("Videos that could not be read: {count}", count=summary.unreadable))
    if summary.unavailable_reason is not None:
        lines.append(no_ffmpeg_text(summary.unavailable_reason))
    return "\n".join(lines)


def describe_suggestion(info: SuggestInfo) -> str:
    return tr(
        "Suggestions made for {groups} {groups:group|groups}: keep {keep}, remove "
        "{remove}, undecided {undecided}. Your own decisions were not changed.",
        groups=info.groups,
        keep=info.keep,
        remove=info.remove,
        undecided=info.undecided,
    )


# --- the page ----------------------------------------------------------------------------


def make_compare_view(worker: LibraryWorker, kind: str) -> CompareView:
    if kind in VIDEO_KINDS:
        return VideoCompareView(worker)
    return AudioCompareView(worker) if kind in SOUND_KINDS else CompareView(worker)


class ReviewPage(QWidget):
    """Groups of ``kind`` on one side, the selected group's files on the other."""

    decisions_settled = Signal()  # every decision asked for was answered
    applied = Signal(object)  # the ApplyInfo of a finished apply
    asking = Signal(bool)  # True while the person is asked to confirm moving files

    def __init__(
        self,
        worker: LibraryWorker,
        kind: str,
        parent: QWidget | None = None,
        *,
        groups: GroupsPage | None = None,
        compare: CompareView | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(f"review_{kind}")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.worker = worker
        self.kind = kind
        self.confirm: Confirmer = ask_to_confirm
        self.groups = groups if groups is not None else GroupsPage(worker, kind)
        if compare is None:
            compare = make_compare_view(worker, kind)
        self.compare = compare
        self._whole: GroupInfo | None = None  # the selected group, of which a part is shown
        self._from = 0  # the first of its files shown
        self.tally: Tally | None = None
        self._tally_generation = 0
        self._ops: deque[Callable[[], None]] = deque()
        self._running = False
        self._undo: list[Step] = []
        self._redo: list[Step] = []
        self._updating = False
        self._plan: PlanInfo | None = None
        self._applying = False
        self._plan_generation = 0
        self._why_generation = 0
        # The choice the preview was made with, as the library takes it ("quarantine" or
        # "trash"); the plan itself names this system's bin, such as "recycle_bin".
        self.planned_backend: str | None = None
        self.groups.group_selected.connect(self._group_selected)

        self._build()
        self._keys = self._key_table()
        self._watch_keys()
        worker.busy_changed.connect(self._update_buttons)
        self._update_buttons()

    # --- building ---

    def _hint_text(self) -> str:
        if isinstance(self.compare, AudioCompareView):
            return tr(
                "Keys: Space play/pause · 1–9 or Left/Right other file, at the same moment · K "
                "keep this, remove the others · Shift+K keep this only · R remove · U undecided · "
                "Down/J next group · Up/F previous group · Ctrl+Z undo · Ctrl+Y redo"
            )
        if isinstance(self.compare, VideoCompareView):
            return tr(
                "Keys: Left/Right other file · K keep this, remove the others · Shift+K keep "
                "this only · R remove · U undecided · Space play/pause · Down/J next group · "
                "Up/F previous group · Ctrl+Z undo · Ctrl+Y redo"
            )
        return tr(
            "Keys: Left/Right other file · K keep this, remove the others · Shift+K keep "
            "this only · R remove · U undecided · Down/J/Space next group · Up/F previous "
            "group · Ctrl+Z undo · Ctrl+Y redo"
        )

    def _list_tip(self) -> str:
        if isinstance(self.compare, VideoCompareView | AudioCompareView):
            return tr("Down or J: next group. Up or F: previous group.")
        return tr("Down, J or Space: next group. Up or F: previous group.")

    def _build(self) -> None:
        self.only_hints = QLabel(
            tr(
                "These files are only alike by their tags: the same artist and title. Their "
                "sound was not found to be the same, and nothing here is ever marked for removal "
                "by itself. Listen, then decide."
            )
        )
        self.only_hints.setObjectName("onlyHints")
        self.only_hints.setWordWrap(True)
        self.only_hints.setStyleSheet(WARNING_STYLE)
        self.only_hints.setVisible(self.kind == AUDIO_TAGS)
        why = tr("W why").replace(" ", "\u00a0")  # the key and its word on one line
        self.hint = QLabel(f"{self._hint_text()} · {why}")
        self.hint.setObjectName("reviewHint")
        self.hint.setWordWrap(True)
        self.summary = Notice()
        self.summary.setObjectName("reviewSummary")
        self.part = QLabel("")
        self.part.setObjectName("reviewPart")
        self.part.setWordWrap(True)
        self.part.hide()
        self.message = Notice()
        self.message.setObjectName("reviewMessage")
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.buttons: dict[str, QPushButton] = {}
        bar = FlowLayout()  # ten buttons: on a narrow window they take two or three lines
        for name, text, tip, slot in self._action_buttons():
            button = QPushButton(text)
            button.setObjectName(name)
            button.setToolTip(tip)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # keys stay with the review
            button.clicked.connect(slot)
            self.buttons[name] = button
            bar.addWidget(button)
        self.find_button = QPushButton(find_button_text(self.kind))
        self.find_button.setObjectName("reviewFind")
        self.find_button.setToolTip(
            one_search_text()
            if self.kind in SOUND_KINDS
            else tr("Search the library again for this kind of group.")
        )
        self.find_button.clicked.connect(self.find_groups)
        bar.addWidget(self.find_button)
        self.suggest_button = QPushButton(tr("Suggest"))
        self.suggest_button.setObjectName("reviewSuggest")
        self.suggest_button.setToolTip(
            tr("Suggest which file to keep in every group. Your own decisions are not changed.")
        )
        self.suggest_button.clicked.connect(self.suggest)
        self.suggest_button.setVisible(self.kind != AUDIO_TAGS)  # a hint suggests nothing
        self.apply_button = QPushButton(tr("Apply decisions…"))
        self.apply_button.setObjectName("reviewApply")
        self.apply_button.setToolTip(
            tr("Show what would move, then move the files marked remove. Nothing is deleted.")
        )
        self.apply_button.clicked.connect(self.open_preview)
        bar.addWidget(self.suggest_button)
        bar.addWidget(self.apply_button)

        self.groups.list.setToolTip(self._list_tip())
        self.compare.setToolTip(tr("Left and Right: other file. K, R, U: decide about it."))
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.groups)
        splitter.addWidget(self.compare)
        splitter.setStretchFactor(1, 3)
        review = QWidget()
        review_layout = QVBoxLayout(review)
        review_layout.setContentsMargins(0, 0, 0, 0)
        review_layout.addWidget(splitter)

        self.panel = self._build_panel()
        self._stack = QStackedLayout()
        self._stack.addWidget(review)
        self._stack.addWidget(self.panel)
        self.why = WhyPanel()
        self.why.closed.connect(self.close_why)
        self._stack.addWidget(self.why)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.only_hints)
        layout.addWidget(self.hint)
        layout.addLayout(bar)
        layout.addWidget(self.summary)
        layout.addWidget(self.message)
        layout.addWidget(self.part)
        layout.addLayout(self._stack, 1)
        self._show_summary()

    def _action_buttons(self) -> list[tuple[str, str, str, Callable[[], None]]]:
        return [
            ("reviewKeep", tr("Keep"), tr("Keep this file, remove the others (K)"), self.keep_only),
            (
                "reviewKeepThis",
                tr("Keep, leave others"),
                tr("Keep this file, leave the others as they are (Shift+K)"),
                self.keep,
            ),
            ("reviewRemove", tr("Remove"), tr("Mark this file remove (R)"), self.remove),
            ("reviewUndecided", tr("Undecided"), tr("Back to undecided (U)"), self.undecide),
            ("reviewUndo", tr("Undo"), tr("Take back the last decision (Ctrl+Z)"), self.undo),
            ("reviewRedo", tr("Redo"), tr("Do it again (Ctrl+Y or Ctrl+Shift+Z)"), self.redo),
            (
                "reviewWhy",
                tr("Why?"),
                tr("Why each file is kept, removed or left open (W)"),
                self.toggle_why,
            ),
        ]

    def _build_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("applyPanel")
        self.panel_title = QLabel(tr("Apply decisions"))
        self.panel_title.setObjectName("applyTitle")
        bold = self.panel_title.font()
        bold.setBold(True)
        self.panel_title.setFont(bold)
        self.quarantine_radio = QRadioButton(tr("Quarantine folder (default)"))
        self.quarantine_radio.setObjectName("applyQuarantine")
        self.quarantine_radio.setChecked(True)
        self.trash_radio = QRadioButton(tr("Recycle Bin / Trash"))
        self.trash_radio.setObjectName("applyTrash")
        self.quarantine_radio.toggled.connect(self._backend_changed)
        self.plan_label = WrapLabel()
        self.plan_label.setObjectName("applyPlanSummary")
        self.preview = QPlainTextEdit()
        self.preview.setObjectName("applyPreview")
        self.preview.setReadOnly(True)
        self.result = QPlainTextEdit()
        self.result.setObjectName("applyResult")
        self.result.setReadOnly(True)
        self.confirm_button = QPushButton(tr("Move the files"))
        self.confirm_button.setObjectName("applyConfirm")
        self.confirm_button.clicked.connect(self.confirm_apply)
        self.close_button = QPushButton(tr("Cancel"))
        self.close_button.setObjectName("applyClose")
        self.close_button.clicked.connect(self.close_panel)

        where = FlowLayout()
        where.addWidget(self.quarantine_radio)
        where.addWidget(self.trash_radio)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.confirm_button)
        buttons.addWidget(self.close_button)
        layout = QVBoxLayout(panel)
        layout.addWidget(self.panel_title)
        layout.addLayout(where)
        layout.addWidget(self.plan_label)
        layout.addWidget(self.preview, 1)
        layout.addWidget(self.result, 1)
        layout.addLayout(buttons)
        self.result.hide()
        return panel

    # --- loading ---

    def refresh(self, *, go_on: bool = False) -> None:
        """Reload the list and the summary. The selected group stays selected; with ``go_on``
        the next one that has something to decide is selected."""
        self.groups.refresh(go_on=go_on)
        self._read_summary()

    def _read_summary(self) -> None:
        self._tally_generation += 1
        generation = self._tally_generation
        self.tally = None
        self._show_summary()
        self.worker.submit(
            tr("Reading the decisions"),
            read_tally(self.kind),
            on_done=partial(self._summary_read, generation),
            on_error=self._failed_quietly,
            quiet=True,
        )

    def _summary_read(self, generation: int, result: object) -> None:
        if generation == self._tally_generation and isinstance(result, Tally):
            self.tally = result
            self._show_summary()
            self._update_buttons()

    def _show_summary(self) -> None:
        if self.tally is None:
            self.summary.setText(tr("Reading the decisions"))
            return
        self.summary.setText(
            tr(
                "{groups} {groups:group|groups} decided, {files} {files:file|files} "
                "to remove, {size} to free",
                groups=self.tally.groups,
                files=self.tally.files,
                size=human_size(self.tally.size),
            )
        )

    def _failed_quietly(self, error: BaseException) -> None:
        self.message.setText(describe_error(error))

    # --- following a phone ---

    def phone_writing(self) -> None:
        """A decision of a phone is queued: a preview read before it is not true any more."""
        previewing = (
            self._stack.currentWidget() is self.panel
            and not self._applying
            and not self.confirm_button.isHidden()  # hidden once it shows a result
        )
        if previewing:
            self.close_panel()
            self.message.setText(
                tr(
                    "The phone changed a decision, so the preview was closed. Open it again "
                    "to see what would move."
                )
            )

    def read_again(self) -> None:
        """Read the decisions of the groups in sight, and the totals.

        Unlike ``refresh`` the rows and badges change where they stand, so a person in the
        middle of a group keeps the file, the zoom and the place in a video.
        """
        if self.worker.directory is None:
            return
        ids = self._groups_in_sight()
        tally = read_tally(self.kind)

        def work(library: Library, job: JobContext) -> tuple[list[GroupInfo], Tally]:
            found = []
            for group_id in ids:
                try:
                    found.append(library.group(group_id))
                except MediaSiftError:
                    continue  # gone since; the next refresh drops its row
            return found, tally(library, job)

        self.worker.submit(
            tr("Reading the decisions"),
            work,
            on_done=self._read_again,
            on_error=self._failed_quietly,
            quiet=True,
        )

    def _groups_in_sight(self) -> list[int]:
        """The selected group and the rows of the list that can be seen."""
        view = self.groups.list
        ids = [] if self._whole is None else [self._whole.id]
        first = view.indexAt(QPoint(view.viewport().width() // 2, 1))
        row = first.row() if first.isValid() else 0
        while (group := self.groups.model.group_at(row)) is not None:
            if view.visualRect(view.model().index(row, 0)).top() > view.viewport().height():
                break
            if group.id not in ids:
                ids.append(group.id)
            row += 1
        return ids

    def _read_again(self, answer: object) -> None:
        if not isinstance(answer, tuple):
            return
        groups, tally = answer
        explain = False
        self._updating = True  # the rows and badges change; the pictures stay
        try:
            for group in groups:
                row = self.groups.model.row_of(group.id)
                if row is None or self.groups.model.group_at(row) == group:
                    continue
                self.groups.replace_group(group)
                if self._whole is not None and self._whole.id == group.id:
                    self._whole = group
                    self.compare.update_decisions(self._part_of(group))
                    explain = True
        finally:
            self._updating = False
        self.tally = tally
        self._show_summary()
        self._update_buttons()
        if explain:
            self._explain_again()

    # --- which key does what ---

    def _key_table(self) -> dict[tuple[int, Qt.KeyboardModifier], Callable[[], None]]:
        none, shift = Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier
        ctrl = Qt.KeyboardModifier.ControlModifier
        key = Qt.Key
        space = self.next_group
        if isinstance(self.compare, VideoCompareView | AudioCompareView):
            space = self.compare.toggle_play  # where something plays; the others page on
        numbers: dict[tuple[int, Qt.KeyboardModifier], Callable[[], None]] = {}
        if isinstance(self.compare, AudioCompareView):
            for index in range(9):
                numbers[(key.Key_1 + index, none)] = partial(self.compare.set_current, index)
        return numbers | {
            (key.Key_Left, none): self.file_to_the_left,
            (key.Key_Right, none): self.file_to_the_right,
            (key.Key_K, none): self.keep_only,
            (key.Key_K, shift): self.keep,
            (key.Key_R, none): self.remove,
            (key.Key_U, none): self.undecide,
            (key.Key_W, none): self.toggle_why,
            (key.Key_Down, none): self.next_group,
            (key.Key_J, none): self.next_group,
            (key.Key_Space, none): space,
            (key.Key_Up, none): self.previous_group,
            (key.Key_F, none): self.previous_group,
            (key.Key_Z, ctrl): self.undo,
            (key.Key_Z, ctrl | shift): self.redo,
            (key.Key_Y, ctrl): self.redo,
        }

    def _watch_keys(self) -> None:
        """Look at the keys of every child, so they work wherever the focus is."""
        self.installEventFilter(self)
        for child in self.findChildren(QWidget):
            child.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.KeyPress or not isinstance(event, QKeyEvent):
            return False
        if self._applying or self._stack.currentWidget() is self.panel:
            return False  # the review is out of sight; the panel's own keys apply
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if self.why_open:  # the other keys scroll it; none may decide about files out of sight
            if modifiers or event.key() not in (Qt.Key.Key_Escape, Qt.Key.Key_W):
                return False
            self.close_why()
            return True
        action = self._keys.get((event.key(), modifiers))
        if action is None or not self._wants(event.key()):
            return False
        action()
        return True

    @staticmethod
    def _wants(key: int) -> bool:
        """False where the key belongs to the widget in focus: typing, or Space on a button."""
        focus = QApplication.focusWidget()
        if isinstance(focus, _TEXT_INPUTS):
            return False
        if isinstance(focus, QComboBox) and focus.isEditable():
            return False
        return not (key == Qt.Key.Key_Space and isinstance(focus, QAbstractButton))

    # --- moving ---

    def _rtl(self) -> bool:
        return self.layoutDirection() == Qt.LayoutDirection.RightToLeft

    def file_to_the_right(self) -> None:
        """The file on the right of the screen (the previous one in a right-to-left layout)."""
        self._move_file(-1 if self._rtl() else 1)

    def file_to_the_left(self) -> None:
        self._move_file(1 if self._rtl() else -1)

    def _move_file(self, step: int) -> None:
        """The next file or the one before, also when it is not among the ones shown."""
        index = self.compare.current_index
        if index < 0 or self._whole is None:
            return
        shown, wanted = len(self.compare.members()), self._from + index + step
        if 0 <= index + step < shown:
            self.compare.set_current(index + step)
        elif 0 <= wanted < len(self._whole.members):
            self._show_part(wanted // SHOWN_FILES * SHOWN_FILES)
            self.compare.set_current(wanted - self._from)

    # --- a part of a large group ---

    def _part_of(self, group: GroupInfo) -> GroupInfo:
        """``group`` with only the files that are shown."""
        if len(group.members) <= SHOWN_FILES:
            return group
        members = group.members
        if self.kind in SOUND_KINDS:  # shown first there, so it must be in the first part
            members = tuple(centre_first(members))
        return replace(group, members=members[self._from : self._from + SHOWN_FILES])

    def _show_part(self, start: int) -> None:
        """Show the files of the selected group from ``start`` on, and say which they are."""
        self._from = start
        group = self._whole
        self.compare.show_group(None if group is None else self._part_of(group))
        large = group is not None and len(group.members) > SHOWN_FILES
        self.part.setVisible(large)
        if group is None or not large:
            return
        self.compare.text.setText(group_heading(group))
        self.part.setText(
            tr(
                "Files {first} to {last} of {count} are shown. Left and Right go on to the "
                "others. Keep (K) marks all the others remove, those not shown included.",
                first=start + 1,
                last=start + len(self.compare.members()),
                count=len(group.members),
            )
        )

    def next_group(self) -> None:
        if not self.groups.select_next():
            self.message.setText(tr("This is the last group."))

    def previous_group(self) -> None:
        if not self.groups.select_previous():
            self.message.setText(tr("This is the first group."))

    def _group_selected(self, group: object) -> None:
        if self._updating:
            return  # the badges are updated in place, the pictures stay
        self._whole = group if isinstance(group, GroupInfo) else None
        self._show_part(0)
        self._update_buttons()
        self._explain_again()

    # --- deciding ---

    def keep_only(self) -> None:
        self._decide(KEEP_ONLY)

    def keep(self) -> None:
        self._decide(KEEP)

    def remove(self) -> None:
        self._decide(REMOVE)

    def undecide(self) -> None:
        self._decide(UNDECIDED)

    def _decide(self, mode: str) -> None:
        group, index = self._whole, self.compare.current_index
        if group is None or not 0 <= index < len(self.compare.members()):
            return
        file_id = self.compare.members()[index].file_id
        if leaves_nothing(group, choices_for(mode, group, file_id)):
            self.message.setText(refusal_text())
            return
        self.message.setText("")
        self._enqueue(partial(self._start_decide, group.id, file_id, mode))

    def undo(self) -> None:
        self._enqueue(partial(self._start_restore, self._undo, self._redo))

    def redo(self) -> None:
        self._enqueue(partial(self._start_restore, self._redo, self._undo))

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    @property
    def idle(self) -> bool:
        """True when every decision asked for has been answered."""
        return not self._running and not self._ops

    def _enqueue(self, start: Callable[[], None]) -> None:
        self._ops.append(start)
        self._next_op()

    def _next_op(self) -> None:
        if not self._running and self._ops:
            self._running = True
            self._ops.popleft()()

    def _op_finished(self) -> None:
        self._running = False
        self._update_buttons()
        if self._ops:
            self._next_op()
        else:
            self.decisions_settled.emit()

    def _start_decide(self, group_id: int, file_id: int, mode: str) -> None:
        def work(library: Library, _job: JobContext) -> Outcome:
            return decide(library, group_id, file_id, mode)

        self.worker.submit(
            tr("Saving your decision"),
            work,
            on_done=self._decided,
            on_error=self._op_failed,
            quiet=True,
        )

    def _decided(self, outcome: object) -> None:
        if isinstance(outcome, Outcome):
            if outcome.refused:
                self.message.setText(outcome.refused)
            elif outcome.group is not None and outcome.before is not None:
                self._remember(self._undo, Step(outcome.before, outcome.group))
                self._redo.clear()
                self._show(outcome.group, outcome.before)
        self._op_finished()

    def _start_restore(self, source: list[Step], target: list[Step]) -> None:
        if not source:
            self.message.setText(tr("Nothing to take back or do again."))
            self._op_finished()
            return
        step = source.pop()

        def work(library: Library, _job: JobContext) -> Outcome:
            return restore(library, step)

        def failed(error: BaseException) -> None:
            source.append(step)  # still the state to go back to
            self._op_failed(error)

        self.worker.submit(
            tr("Restoring your decisions"),
            work,
            on_done=partial(self._restored, target),
            on_error=failed,
            quiet=True,
        )

    def _restored(self, target: list[Step], outcome: object) -> None:
        if isinstance(outcome, Outcome) and outcome.group is not None and outcome.before:
            if outcome.refused:  # the step is dropped: it can no longer be taken
                self._show(outcome.group, outcome.before, jump=True)
                self._read_summary()  # what was decided since is not in the totals yet
                self.message.setText(outcome.refused)
            else:
                self._remember(target, Step(outcome.before, outcome.group))
                self._show(outcome.group, outcome.before, jump=True)
                self.message.setText(tr("The decisions of that group are back as they were."))
        elif isinstance(outcome, Outcome) and outcome.refused:  # the step is dropped here too
            self.message.setText(outcome.refused)
        self._op_finished()

    def _op_failed(self, error: BaseException) -> None:
        self.message.setText(describe_error(error))
        self._op_finished()

    @staticmethod
    def _remember(stack: list[Step], step: Step) -> None:
        stack.append(step)
        del stack[:-HISTORY_DEPTH]

    def _show(self, group: GroupInfo, before: GroupInfo, *, jump: bool = False) -> None:
        """The row, the badges and the summary from the group the library returned."""
        self._updating = True
        try:
            self.groups.replace_group(group)
            if self._whole is not None and self._whole.id == group.id:
                self._whole = group
                self.compare.update_decisions(self._part_of(group))
        finally:
            self._updating = False
        if jump:
            current = self.groups.current_group()
            if (current is None or current.id != group.id) and self.groups.select_group(group.id):
                self.compare.set_current(0)
        if self.tally is not None:
            self.tally = self.tally + tally_of(group) - tally_of(before)
            self._show_summary()
        self._update_buttons()
        self._explain_again()

    # --- why ---

    @property
    def why_open(self) -> bool:
        return self._stack.currentWidget() is self.why

    def toggle_why(self) -> None:
        """Open "Why?" for the selected group, or go back from it to the files."""
        if self.why_open:
            self.close_why()
        elif self.compare.group is not None and self._stack.currentWidget() is not self.panel:
            self._stack.setCurrentWidget(self.why)
            self._explain_again()
            self.why.setFocus()

    def close_why(self) -> None:
        if self.why_open:
            self._why_generation += 1  # an answer still on its way is not wanted
            self._stack.setCurrentIndex(0)
            self.setFocus()

    def _explain_again(self) -> None:
        """Read the reasons of the group shown, when "Why?" is open; no group, nothing to say."""
        if not self.why_open:
            return
        group = self.compare.group
        if group is None:
            self.close_why()
            return
        self._why_generation += 1
        self.why.show_message(tr("Reading the reasons"))
        # In turn with the decisions, so that it tells what the last key press decided.
        self._enqueue(partial(self._start_explain, self._why_generation, group))

    def _start_explain(self, generation: int, group: GroupInfo) -> None:
        if generation != self._why_generation:
            self._op_finished()  # closed, or another group by now
            return

        def work(library: Library, _job: JobContext) -> tuple[FileExplanation, ...]:
            return library.explain_group(group.id)

        self.worker.submit(
            tr("Reading the reasons"),
            work,
            on_done=partial(self._explained, generation, group.kind),
            on_error=partial(self._not_explained, generation),
            quiet=True,
        )

    def _explained(self, generation: int, kind: str, files: object) -> None:
        if generation == self._why_generation and isinstance(files, tuple):
            self.why.show_lines(why_lines(kind, files))
        self._op_finished()

    def _not_explained(self, generation: int, error: BaseException) -> None:
        if generation == self._why_generation:
            self.why.show_message(
                tr("The reasons cannot be read: {error}", error=describe_error(error))
            )
        self._op_finished()

    # --- finding ---

    def find_groups(self) -> None:
        """Search the library for this kind of group again, as a job; then show the result."""
        if self.worker.busy:
            return
        self.worker.submit(
            find_label(self.kind),
            find_work(self.kind),
            on_done=self._found,
            on_error=self._failed_quietly,
            quiet=False,
        )

    def _found(self, summary: object) -> None:
        self.message.setText(describe_found(summary))
        self._undo.clear()  # the groups were made again: earlier states describe old ones
        self._redo.clear()
        self.refresh()

    # --- suggesting ---

    def suggest(self) -> None:
        """Write automatic suggestions for this kind, as a job. Nothing of yours changes."""
        if self.worker.busy:
            return
        kind = self.kind

        def work(library: Library, job: JobContext) -> SuggestInfo:
            return library.suggest(kind, job)

        self.worker.submit(
            tr("Suggesting files to keep"),
            work,
            on_done=self._suggested,
            on_error=self._failed_quietly,
            quiet=False,
        )

    def _suggested(self, info: object) -> None:
        if isinstance(info, SuggestInfo):
            self.message.setText(describe_suggestion(info))
        self._undo.clear()  # the earlier states no longer describe the groups
        self._redo.clear()
        self.refresh()

    # --- applying ---

    @property
    def backend(self) -> str:
        return QUARANTINE if self.quarantine_radio.isChecked() else TRASH

    def can_apply(self) -> bool:
        """Not while a job runs, and not when nothing is marked remove."""
        return (
            not self.worker.busy
            and not self._applying
            and self.tally is not None
            and self.tally.files > 0
        )

    def open_preview(self) -> None:
        """Open the panel and fill it from a dry run. Nothing changes on disk."""
        if not self.can_apply():
            return
        self.result.hide()
        self.preview.show()
        self.close_button.setText(tr("Cancel"))
        self.confirm_button.show()
        self.panel_title.setText(tr("Apply decisions"))
        self._stack.setCurrentWidget(self.panel)
        self._plan_preview()

    def _plan_preview(self) -> None:
        self._plan = None
        self._plan_generation += 1
        generation = self._plan_generation
        self.confirm_button.setEnabled(False)
        self.plan_label.setText(tr("Reading what would move…"))
        self.preview.setPlainText("")
        kind, backend = self.kind, self.backend
        self.planned_backend = backend

        def work(library: Library, job: JobContext) -> PlanInfo:
            return library.plan(kind, None, backend, job)

        self.worker.submit(
            tr("Planning what would move"),
            work,
            on_done=partial(self._planned, generation),
            on_error=partial(self._plan_failed, generation),
            quiet=False,
        )
        self._update_buttons()

    def _planned(self, generation: int, plan: object) -> None:
        if generation != self._plan_generation or not isinstance(plan, PlanInfo):
            return
        self._plan = plan
        self.plan_label.setText(plan_summary(plan))
        self.preview.setPlainText(describe_plan(plan))
        self.confirm_button.setEnabled(bool(plan.files))
        self._update_buttons()

    def _plan_failed(self, generation: int, error: BaseException) -> None:
        if generation == self._plan_generation:
            self.plan_label.setText(describe_error(error))

    def _backend_changed(self) -> None:
        """Another place means other destinations: plan again so the preview is true."""
        in_preview = self._stack.currentWidget() is self.panel and not self._applying
        if in_preview and self.preview.isVisibleTo(self.panel):
            self._plan_preview()

    def confirm_apply(self) -> None:
        """Ask, then move the files as a job. Answering no changes nothing."""
        plan, backend = self._plan, self.planned_backend
        if plan is None or backend is None or not plan.files or self._applying or self.worker.busy:
            return
        self.asking.emit(True)  # no decision may arrive while the question is open
        try:
            agreed = self.confirm(self, confirmation_text(plan))
        finally:
            self.asking.emit(False)
        if not agreed:
            return
        self._applying = True
        self.confirm_button.setEnabled(False)
        self.plan_label.setText(tr("Moving the files…"))
        kind = self.kind

        def work(library: Library, job: JobContext) -> tuple[PlanInfo, ApplyInfo]:
            let_go_of_files()  # Windows moves no file that is still being played or read
            return library.apply(kind, None, backend, job)

        self.worker.submit(
            tr("Moving the files marked remove"),
            work,
            on_done=self._apply_done,
            on_error=self._apply_failed,
            quiet=False,
        )
        self._update_buttons()

    def _apply_done(self, answer: object) -> None:
        self._applying = False
        if isinstance(answer, tuple) and len(answer) == 2 and isinstance(answer[1], ApplyInfo):
            info = answer[1]
            self._show_result(describe_apply(info))
            self.applied.emit(info)
        self._undo.clear()  # the files moved: old decisions can no longer be put back
        self._redo.clear()
        self.refresh(go_on=True)
        self._update_buttons()

    def _apply_failed(self, error: BaseException) -> None:
        self._applying = False
        self._show_result(tr("Nothing was moved: {error}", error=describe_error(error)))
        self._update_buttons()

    def _show_result(self, text: str) -> None:
        self.panel_title.setText(tr("Result"))
        self.plan_label.setText("")
        self.preview.hide()
        self.result.setPlainText(text)
        self.result.show()
        self.confirm_button.hide()
        self.close_button.setText(tr("Close"))

    def close_panel(self) -> None:
        """Back to the review. While files are moving the panel stays."""
        if self._applying:
            return
        self._plan_generation += 1  # a plan still on its way is not wanted
        self._plan = None
        self._stack.setCurrentIndex(0)
        self.setFocus()

    # --- buttons ---

    def _update_buttons(self, _busy: bool | None = None) -> None:
        busy = self.worker.busy
        self.find_button.setEnabled(not busy)
        self.suggest_button.setEnabled(not busy)
        self.apply_button.setEnabled(self.can_apply())
        self.buttons["reviewUndo"].setEnabled(bool(self._undo))
        self.buttons["reviewRedo"].setEnabled(bool(self._redo))
        self.buttons["reviewWhy"].setEnabled(self.compare.group is not None)
        self.confirm_button.setEnabled(
            self._plan is not None and bool(self._plan.files) and not busy and not self._applying
        )
