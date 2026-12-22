"""The Rules page: how the file to keep is suggested in each kind of group.

What is changed on the page is a draft. "Try" says what the suggestions would be with it and
saves nothing; "Save" stores it, which changes no decision until the suggestions are run again.
Your own decisions are never changed by either.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial

from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import (
    EXACT,
    KINDS,
    VIDEO_CLIP,
    ConfigError,
    JobContext,
    Library,
    RulePreview,
    RuleSetInfo,
    SuggestInfo,
)
from mediasift.gui.common import WARNING_STYLE, describe_error, kind_title
from mediasift.gui.i18n import tr
from mediasift.gui.rules.draft import Draft, Loaded
from mediasift.gui.rules.editor import RulesEditor
from mediasift.gui.rules.text import kind_note, preview_text, suggested_text
from mediasift.gui.rules.widgets import wrapped
from mediasift.gui.worker import LibraryWorker

Confirmer = Callable[[QWidget, str], bool]


def ask_to_confirm(parent: QWidget, text: str) -> bool:
    """The system's yes/no question, No by default. Tests replace it."""
    answer = QMessageBox.question(
        parent,
        tr("Rules"),
        text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes


def load(library: Library, job: JobContext, *, kind: str) -> Loaded:
    """Work for the worker. No rule can be set for clips, so their folder lists are always the
    ones nothing was changed about: built in, or from ``config.toml``."""
    return Loaded(library.keeper_rules(kind), library.keeper_rules(VIDEO_CLIP).folders)


@dataclass(slots=True)
class RulesState:
    """What outlives the page while the window is open (a change of language makes the pages
    again): the drafts not saved, the kinds saved but not suggested again, the kind shown."""

    drafts: dict[str, Draft] = field(default_factory=dict)
    unsuggested: set[str] = field(default_factory=set)
    kind: str = EXACT


class RulesPage(QWidget):
    """A choice of kind, the editor, and the buttons that try, save and discard the draft."""

    def __init__(
        self,
        worker: LibraryWorker,
        state: RulesState | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("rulesPage")
        self.worker = worker
        self.state = state if state is not None else RulesState()
        self.confirm: Confirmer = ask_to_confirm
        self.loaded: Loaded | None = None
        self.preview: RulePreview | None = None
        self._generation = 0
        self._busy = False
        self._job = 0
        self._build()
        worker.busy_changed.connect(self._update)
        worker.job_finished.connect(self._job_finished)
        self._update()

    # --- building ---

    def _build(self) -> None:
        intro = wrapped(
            "rulesIntro",
            tr(
                "Rules suggest which file of a group to keep. Your own decisions always win, and "
                "no rule can change what protects files."
            ),
        )
        self.kind_box = QComboBox()
        self.kind_box.setObjectName("rulesKind")
        for kind in KINDS:
            self.kind_box.addItem(kind_title(kind), kind)
        self.kind_box.setCurrentIndex(self.kind_box.findData(self.state.kind))
        self.kind_box.currentIndexChanged.connect(self._kind_chosen)
        label = QLabel(tr("Kind of group:"))
        label.setBuddy(self.kind_box)
        choice = QHBoxLayout()
        choice.addWidget(label)
        choice.addWidget(self.kind_box)
        choice.addStretch(1)

        self.error = wrapped("rulesError")
        self.error.setStyleSheet(WARNING_STYLE)
        self.reset_all_button = self._button(
            "rulesResetAll", tr("Go back to the built-in rules for every kind…"), self.reset_all
        )
        self.note = wrapped("rulesNote")
        self.editor = RulesEditor()
        self.editor.edited.connect(self._edited)
        self.editor.refused.connect(self._say)

        self.status = wrapped("rulesStatus")
        self.status.setStyleSheet("font-weight: bold;")
        self.message = wrapped("rulesMessage")
        self.try_button = self._button("rulesTry", tr("Try"), self.try_rules)
        self.save_button = self._button("rulesSave", tr("Save"), self.save)
        self.discard_button = self._button("rulesDiscard", tr("Discard changes"), self.discard)
        self.built_in_button = self._button(
            "rulesBuiltIn", tr("Back to the built-in rules"), self.back_to_built_in
        )
        self.saved_label = wrapped(
            "rulesSaved", tr("Saved. Decisions have not changed yet: suggest again to use it.")
        )
        self.suggest_button = self._button("rulesSuggest", tr("Suggest again"), self.suggest)

        buttons = QHBoxLayout()
        for button in (self.try_button, self.save_button, self.discard_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        buttons.addWidget(self.built_in_button)
        after = QHBoxLayout()
        after.addWidget(self.saved_label, 1)
        after.addWidget(self.suggest_button)

        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addLayout(choice)
        layout.addWidget(self.error)
        layout.addWidget(self.reset_all_button)
        layout.addWidget(self.note)
        layout.addWidget(self.editor, 1)
        layout.addStretch(0)
        layout.addWidget(self.status)
        layout.addWidget(self.message)
        layout.addLayout(buttons)
        layout.addLayout(after)
        self.error.hide()
        self.reset_all_button.hide()
        self.note.hide()
        self.editor.hide()

    def _button(self, name: str, text: str, slot: Callable[[], None]) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        button.clicked.connect(slot)
        return button

    # --- reading ---

    @property
    def kind(self) -> str:
        return self.state.kind

    @property
    def draft(self) -> Draft:
        """The draft of the kind shown; an empty one is not kept until something changes."""
        return self.state.drafts.get(self.kind) or Draft()

    def refresh(self) -> None:
        """Read the rules again. The draft stays."""
        self._generation += 1
        self.worker.submit(
            tr("Reading the rules"),
            partial(load, kind=self.kind),
            on_done=partial(self._loaded, self._generation),
            on_error=partial(self._load_failed, self._generation),
            quiet=True,
        )

    def _loaded(self, generation: int, loaded: object) -> None:
        if generation != self._generation or not isinstance(loaded, Loaded):
            return
        self.error.hide()
        self.reset_all_button.hide()
        self.loaded = loaded
        self._show()

    def _load_failed(self, generation: int, error: BaseException) -> None:
        if generation != self._generation:
            return
        self.loaded = None
        self.preview = None
        self.error.setText(describe_error(error))
        self.error.show()
        self.reset_all_button.setVisible(isinstance(error, ConfigError))
        self.note.hide()
        self.editor.hide()
        self._update()

    def _show(self) -> None:
        assert self.loaded is not None
        info = self.loaded.info
        self.note.setText(kind_note(info.kind, info.note))
        self.note.setVisible(bool(info.note))
        self.editor.setVisible(info.editable)
        if info.editable:
            draft = self.draft
            self.editor.show_rules(self.loaded, draft)
            self._show_preview()
        self._update()

    def _show_preview(self) -> None:
        self.editor.result.setPlainText("" if self.preview is None else preview_text(self.preview))

    def _kind_chosen(self, index: int) -> None:
        self.state.kind = self.kind_box.itemData(index)
        self.loaded = None
        self.preview = None
        self.message.setText("")
        self.editor.result.setPlainText("")
        self._update()
        self.refresh()

    # --- the draft ---

    def _edited(self) -> None:
        """Keep the draft of the editor while there is something in it to save."""
        assert self.loaded is not None
        draft = self.editor.draft
        if draft.is_empty(self.loaded.info):
            self.state.drafts.pop(self.kind, None)
        else:
            self.state.drafts[self.kind] = draft
        self._forget_preview()
        self.message.setText("")
        self._update()

    def _forget_preview(self) -> None:
        if self.preview is not None:
            self.preview = None
            self._show_preview()

    def discard(self) -> None:
        self.state.drafts.pop(self.kind, None)
        self.preview = None
        self.message.setText("")
        self._show()

    def back_to_built_in(self) -> None:
        """Put the built-in rules in the draft, to be tried or saved like any other change."""
        if self.loaded is None:
            return
        draft = Draft(from_built_in=True)
        if draft.is_empty(self.loaded.info):
            self.discard()
            return
        self.state.drafts[self.kind] = draft
        self.preview = None
        self.message.setText("")
        self._show()

    # --- jobs ---

    def _start(
        self,
        label: str,
        work: Callable[[Library, JobContext], object],
        on_done: Callable[[object], None],
    ) -> None:
        """Run ``work`` as a job; the controls wait for its answer."""
        self._busy = True
        self.message.setText("")
        self._job = self.worker.submit(
            label, work, on_done=on_done, on_error=self._job_failed, quiet=False
        )
        self._update()

    def _job_failed(self, error: BaseException) -> None:
        self._busy = False
        self._say(describe_error(error))
        self._update()

    def _job_finished(self, task_id: int, error: object) -> None:
        """After a job that was not this page's, what was tried may no longer be true."""
        if task_id != self._job and error is None:
            self._forget_preview()
            self._update()

    def _say(self, text: str) -> None:
        self.message.setText(text)

    def try_rules(self) -> None:
        """What the suggestions would be with the draft. Nothing is decided or saved."""
        if not self._free():
            return
        kind, draft = self.kind, self.draft
        changes, reset = draft.changes(), draft.from_built_in

        def work(library: Library, job: JobContext) -> RulePreview:
            return library.preview_keeper_rules(kind, changes, job, from_built_in=reset)

        self.preview = None
        self._show_preview()
        self._start(tr("Trying the rules"), work, self._tried)

    def _tried(self, preview: object) -> None:
        self._busy = False
        if isinstance(preview, RulePreview) and preview.kind == self.kind:
            self.preview = preview
            self._show_preview()
            self.editor.tabs.setCurrentWidget(self.editor.result)
        self._update()

    def save(self) -> None:
        """Store the draft. No decision changes until the suggestions are run again."""
        if not self._free() or self.kind not in self.state.drafts:
            return
        kind, draft = self.kind, self.draft
        changes, reset = draft.changes(), draft.from_built_in

        def work(library: Library, job: JobContext) -> RuleSetInfo:
            return library.set_keeper_rules(kind, changes, from_built_in=reset)

        self._start(tr("Saving the rules"), work, partial(self._saved, kind))

    def _saved(self, kind: str, info: object) -> None:
        self._busy = False
        if isinstance(info, RuleSetInfo):
            self.state.drafts.pop(kind, None)
            self.state.unsuggested.add(kind)
            self.preview = None
            if self.loaded is not None and kind == self.kind:
                self.loaded = Loaded(info, self.loaded.built_in_folders)
                self._show()
        self._update()

    def suggest(self) -> None:
        """Run the suggestions again for this kind. Your own decisions are not changed."""
        if not self._free():
            return
        kind = self.kind

        def work(library: Library, job: JobContext) -> SuggestInfo:
            return library.suggest(kind, job)

        self.preview = None
        self._show_preview()
        self._start(tr("Suggesting files to keep"), work, self._suggested)

    def _suggested(self, info: object) -> None:
        self._busy = False
        if isinstance(info, SuggestInfo):
            self.state.unsuggested.discard(info.kind)
            self._say(suggested_text(info))
        self._update()

    def reset_all(self) -> None:
        """For a damaged rules file: ask, then go back to the built-in rules for every kind."""
        if self.worker.busy or self._busy:
            return
        question = tr(
            "Go back to the built-in rules for every kind of group? A copy of the damaged file "
            "is kept beside it."
        )
        if not self.confirm(self, question):
            return

        def work(library: Library, job: JobContext) -> bool:
            library.reset_keeper_rules()
            return True

        self._start(tr("Saving the rules"), work, self._reset_done)

    def _reset_done(self, _answer: object) -> None:
        self._busy = False
        self._update()
        self.refresh()

    def may_close(self) -> bool:
        """False when there are drafts and the person does not want to lose them."""
        if not self.state.drafts:
            return True
        kinds = ", ".join(kind_title(kind) for kind in KINDS if kind in self.state.drafts)
        return self.confirm(
            self,
            tr("Changes to the rules are not saved ({kinds}). Close without saving?", kinds=kinds),
        )

    # --- what can be pressed ---

    def _free(self) -> bool:
        return self.loaded is not None and not self._busy and not self.worker.busy

    def _status_text(self) -> str:
        if self.kind in self.state.drafts:
            if self.preview is None:
                text = tr("Changes not tried and not saved.")
            else:
                text = tr("Changes tried, but not saved.")
            if self.draft.from_built_in:
                text = tr("Back to the built-in rules.") + " " + text
        else:
            text = tr("No unsaved changes.")
        others = [kind for kind in KINDS if kind in self.state.drafts and kind != self.kind]
        if others:
            names = ", ".join(kind_title(kind) for kind in others)
            text += " " + tr("Also not saved: {kinds}.", kinds=names)
        return text

    def _update(self, _busy: bool | None = None) -> None:
        editable = self.loaded is not None and self.loaded.info.editable
        dirty = self.kind in self.state.drafts
        changed = self.loaded is not None and self.loaded.info.changed
        self.status.setText(self._status_text() if editable else "")
        self.status.setVisible(editable)
        self.kind_box.setEnabled(not self._busy)
        self.editor.setEnabled(editable and not self._busy)
        for button in (self.try_button, self.save_button, self.discard_button):
            button.setVisible(editable)
        self.built_in_button.setVisible(editable)
        self.try_button.setEnabled(editable and self._free())
        self.save_button.setEnabled(editable and dirty and self._free())
        self.discard_button.setEnabled(dirty and not self._busy)
        self.built_in_button.setEnabled(
            editable
            and not self._busy
            and (changed or dirty)
            and self.draft != Draft(from_built_in=True)
        )
        offer = editable and self.kind in self.state.unsuggested
        self.saved_label.setVisible(offer)
        self.suggest_button.setVisible(offer)
        self.suggest_button.setEnabled(offer and self._free())
