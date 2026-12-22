"""The controls of the Rules page: the rules on one side, the folders and what Try found on
the other. It shows a draft laid over what is saved, and every control changes only the draft."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QLabel,
    QPlainTextEdit,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import RuleInfo
from mediasift.gui.i18n import is_right_to_left, tr
from mediasift.gui.rules.draft import (
    AVOID,
    NEUTRAL,
    PREFER,
    Draft,
    Loaded,
    chosen_folder,
    folder_rows,
    shown_name,
    typed_folder,
)
from mediasift.gui.rules.widgets import FolderList, RuleRow, wrapped

FolderChooser = Callable[[QWidget], str]


def ask_for_folder(parent: QWidget) -> str:
    """The system's folder dialog; empty when closed. Tests replace it."""
    return QFileDialog.getExistingDirectory(parent, tr("Choose a folder"))


class RulesEditor(QSplitter):
    """``show(loaded, draft)`` fills it; ``edited`` says the person changed the draft."""

    edited = Signal()
    refused = Signal(str)  # why a folder cannot be added

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setObjectName("rulesEditor")
        self.choose_folder: FolderChooser = ask_for_folder
        self.loaded: Loaded | None = None
        self.draft = Draft()
        self.rows: dict[str, RuleRow] = {}
        self._shape: object = None
        self.addWidget(self._make_rules())
        self.addWidget(self._make_side())
        self.setStretchFactor(0, 5)
        self.setStretchFactor(1, 4)
        self.setSizes([560, 460])
        self.setChildrenCollapsible(False)

    # --- building ---

    def _make_rules(self) -> QWidget:
        self.ordered_title = self._heading(
            "rulesOrdered", tr("In order: each before everything after it")
        )
        self.weighed_title = self._heading("rulesWeighed", tr("Weighed together"))
        content = QWidget()
        self._rules_layout = QVBoxLayout(content)
        self._ordered = QVBoxLayout()
        self._weighed = QVBoxLayout()
        self._rules_layout.addWidget(self.ordered_title)
        self._rules_layout.addLayout(self._ordered)
        self._rules_layout.addWidget(self.weighed_title)
        self._rules_layout.addLayout(self._weighed)
        self._rules_layout.addStretch(1)
        self.scroll_area = QScrollArea()
        self.scroll_area.setObjectName("rulesScroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setWidget(content)
        return self.scroll_area

    @staticmethod
    def _heading(name: str, text: str) -> QLabel:
        label = wrapped(name, text)
        label.setStyleSheet("font-weight: bold; font-size: 110%;")
        return label

    def _make_side(self) -> QWidget:
        self.prefer = FolderList(tr("Keep first"), "preferFolders")
        self.avoid = FolderList(tr("Give up first"), "avoidFolders")
        for folders, place in ((self.prefer, PREFER), (self.avoid, AVOID)):
            folders.typed.connect(lambda text, p=place, f=folders: self._typed(f, p, text))
            folders.browse.connect(lambda p=place: self._browse(p))
            folders.removed.connect(lambda names: self._place(names, NEUTRAL))
        self.neutral = wrapped("neutralFolders")
        self.first_box = QCheckBox(tr("My folders come first"))
        self.first_box.setObjectName("foldersFirst")
        self.first_box.toggled.connect(self._first_toggled)
        cost = wrapped(
            "foldersFirstCost",
            tr(
                "The two lists then count before quality: a poorer copy in a good folder can be "
                "kept instead of the better one."
            ),
        )
        folders_tab = QWidget()
        layout = QVBoxLayout(folders_tab)
        layout.addWidget(self.prefer, 1)
        layout.addWidget(self.avoid, 1)
        for widget in (self.neutral, self.first_box, cost):
            layout.addWidget(widget)

        self.result = QPlainTextEdit()
        self.result.setObjectName("rulesPreview")
        self.result.setReadOnly(True)
        self.result.setPlaceholderText(tr("Press Try to see what would change. Nothing is saved."))
        if is_right_to_left():
            # A plain text view keeps right-to-left lines on the left unless it is told.
            option = self.result.document().defaultTextOption()
            option.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute)
            self.result.document().setDefaultTextOption(option)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("rulesTabs")
        self.tabs.addTab(folders_tab, tr("Folders"))
        self.tabs.addTab(self.result, tr("What would change"))
        return self.tabs

    # --- showing ---

    def show_rules(self, loaded: Loaded, draft: Draft) -> None:
        """Show what is saved with the draft laid over it. The rows keep their places and the
        focus; they are made again only when the library lists other rules or another order."""
        self.loaded, self.draft = loaded, draft
        rules = loaded.info.rules
        shape = tuple((r.code, r.ordered, r.levels, r.fixed, r.built_in_level) for r in rules)
        if shape != self._shape:
            self._make_rows(rules)
            self._shape = shape
        for rule in rules:
            row = self.rows[rule.code]
            row.rule = rule
            if not rule.fixed:
                row.show_level(draft.level(rule))
        self._show_folders()

    def _make_rows(self, rules: tuple[RuleInfo, ...]) -> None:
        for row in self.rows.values():
            row.hide()
            row.setParent(None)
            row.deleteLater()
        self.rows = {}
        for rule in rules:
            row = RuleRow(rule)
            row.chosen.connect(self._level_chosen)
            (self._ordered if rule.ordered else self._weighed).addWidget(row)
            self.rows[rule.code] = row
        self.ordered_title.setVisible(any(rule.ordered for rule in rules))
        self.weighed_title.setVisible(any(not rule.ordered for rule in rules))

    def _show_folders(self) -> None:
        assert self.loaded is not None
        folders = self.draft.folders_shown(self.loaded)
        self.prefer.show_rows(folder_rows(folders, PREFER))
        self.avoid.show_rows(folder_rows(folders, AVOID))
        gone = [shown_name(f.name) for f in folders if f.place == NEUTRAL]
        self.neutral.setText(tr("Taken off both lists: {names}", names=", ".join(gone)))
        self.neutral.setVisible(bool(gone))
        blocked = self.first_box.blockSignals(True)
        self.first_box.setChecked(self.draft.first(self.loaded.info))
        self.first_box.blockSignals(blocked)

    # --- changing the draft ---

    def _level_chosen(self, code: str, level: str) -> None:
        row = self.rows[code]
        self.draft.set_level(row.rule, level)
        row.show_level(level)
        self.edited.emit()

    def _first_toggled(self, on: bool) -> None:
        if self.loaded is not None:
            self.draft.set_first(self.loaded.info, on)
            self.edited.emit()

    def _typed(self, folders: FolderList, place: str, text: str) -> None:
        names = typed_folder(text)
        if not names:
            self.refused.emit(tr("This is not the name of a folder: {name}", name=text))
            return
        folders.input.clear()
        self._place(names, place)
        folders.reveal(names)

    def _browse(self, place: str) -> None:
        path = self.choose_folder(self)
        if not path:
            return
        names = chosen_folder(path)
        if not names:
            self.refused.emit(tr("This is not the name of a folder: {name}", name=path))
            return
        self._place(names, place)
        (self.prefer if place == PREFER else self.avoid).reveal(names)

    def _place(self, names: tuple[str, ...], place: str) -> None:
        if self.loaded is None:
            return
        self.draft.place_folders(self.loaded, names, place)
        self._show_folders()
        self.edited.emit()
