"""The parts of the Rules page: one row for a rule, and one list of folders."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut, QWheelEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import RuleInfo
from mediasift.gui.common import WARNING_STYLE
from mediasift.gui.flow import WrapLabel
from mediasift.gui.i18n import tr
from mediasift.gui.rules.draft import OFF, FolderRow
from mediasift.gui.rules.text import folder_line, level_title, rule_words, why_fixed

NAMES_ROLE = Qt.ItemDataRole.UserRole
"""Under it a line of a folder list holds the folder names it stands for."""


class LevelBox(QComboBox):
    """A drop-down that the mouse wheel changes only once it has the focus: scrolling down the
    list of rules must not change a rule on the way."""

    def __init__(self) -> None:
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


def wrapped(name: str, text: str = "") -> QLabel:
    label = WrapLabel(text)
    label.setObjectName(name)
    return label


class RuleRow(QFrame):
    """A rule: its title and sentence, its level, and what has to be said about that level."""

    chosen = Signal(str, str)  # the rule's code, the level picked

    def __init__(self, rule: RuleInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(f"rule_{rule.code}")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.rule = rule
        title, text, cost = rule_words(rule)
        self.title = QLabel(title)
        self.title.setObjectName("ruleTitle")
        self.title.setStyleSheet("font-weight: bold;")
        self.mark = QLabel(tr("● Changed"))
        self.mark.setObjectName("ruleChanged")
        self.text = wrapped("ruleText", text)
        self.lock = wrapped("ruleLock")
        self.warning = wrapped("ruleCost", tr("Warning: {cost}", cost=cost) if cost else "")
        self.warning.setStyleSheet(WARNING_STYLE)
        self.box = LevelBox()
        self.box.setObjectName(f"level_{rule.code}")
        self.box.setAccessibleName(title)
        for level in rule.levels:
            self.box.addItem(level_title(level), level)
        if rule.fixed:
            self.lock.setText(tr("🔒 Cannot be changed: {why}.", why=why_fixed(rule)))
        self.box.setVisible(not rule.fixed)
        self.lock.setVisible(rule.fixed)

        top = QHBoxLayout()
        top.addWidget(self.title)
        top.addWidget(self.mark)
        top.addStretch(1)
        top.addWidget(self.box)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(2)
        layout.addLayout(top)
        for label in (self.text, self.lock, self.warning):
            layout.addWidget(label)
        self.show_level(rule.level)
        self.box.currentIndexChanged.connect(self._picked)

    def show_level(self, level: str) -> None:
        """Show ``level`` without saying it was picked."""
        blocked = self.box.blockSignals(True)
        self.box.setCurrentIndex(self.box.findData(level))
        self.box.blockSignals(blocked)
        self.mark.setVisible(level != self.rule.built_in_level)
        self.warning.setVisible(level == OFF and bool(self.warning.text()))

    def _picked(self, index: int) -> None:
        level = self.box.itemData(index)
        if isinstance(level, str):
            self.chosen.emit(self.rule.code, level)


class FolderList(QGroupBox):
    """A list of folders, with the ways to add one and to take one off."""

    typed = Signal(str)  # a name to add
    browse = Signal()  # "Choose a folder" was pressed
    removed = Signal(object)  # the names of the line to take off

    def __init__(self, title: str, name: str, parent: QWidget | None = None) -> None:
        super().__init__(title, parent)
        self.setObjectName(name)
        self.list = QListWidget()
        self.list.setObjectName(f"{name}List")
        self.list.setAccessibleName(title)
        # A chosen folder is a long path: its start and its end say which one it is.
        self.list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.input = QLineEdit()
        self.input.setObjectName(f"{name}Input")
        self.input.setPlaceholderText(tr("A folder name, such as {example}", example="Scans*"))
        self.input.returnPressed.connect(self._add)
        self.add_button = self._button(f"{name}Add", tr("Add"))
        self.add_button.clicked.connect(self._add)
        self.choose_button = self._button(f"{name}Choose", tr("Choose a folder…"))
        self.choose_button.clicked.connect(self.browse)
        self.remove_button = self._button(f"{name}Remove", tr("Remove from the list"))
        self.remove_button.clicked.connect(self._remove)
        delete = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.list)
        delete.setContext(Qt.ShortcutContext.WidgetShortcut)
        delete.activated.connect(self._remove)
        self.list.currentRowChanged.connect(self._update)

        adding = QHBoxLayout()
        adding.addWidget(self.input, 1)
        adding.addWidget(self.add_button)
        buttons = QHBoxLayout()
        buttons.addWidget(self.choose_button)
        buttons.addStretch(1)
        buttons.addWidget(self.remove_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.list, 1)
        layout.addLayout(adding)
        layout.addLayout(buttons)
        self._update()

    @staticmethod
    def _button(name: str, text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        button.setAutoDefault(False)
        return button

    def show_rows(self, rows: Sequence[FolderRow]) -> None:
        """Show these folders, keeping the line that was selected if it is still there."""
        selected = self.selected()
        current = self.list.currentRow()
        self.list.clear()
        for row in rows:
            item = QListWidgetItem(folder_line(row))
            item.setData(NAMES_ROLE, list(row.names))
            item.setToolTip(item.text())
            self.list.addItem(item)
        names = [list(row.names) for row in rows]
        if selected:
            kept = names.index(selected) if selected in names else min(current, len(rows) - 1)
            self.list.setCurrentRow(kept)
        self._update()

    def reveal(self, names: Sequence[str]) -> None:
        """Select and scroll to the line of these names, so that what was added is seen."""
        for row in range(self.list.count()):
            if self.list.item(row).data(NAMES_ROLE)[0] == names[0]:
                self.list.setCurrentRow(row)
                self.list.scrollToItem(self.list.item(row))

    def selected(self) -> list[str]:
        item = self.list.currentItem()
        return [] if item is None else list(item.data(NAMES_ROLE))

    def _add(self) -> None:
        text = self.input.text().strip()
        if text:
            self.typed.emit(text)

    def _remove(self) -> None:
        names = self.selected()
        if names:
            self.removed.emit(tuple(names))

    def _update(self, _row: int = -1) -> None:
        self.remove_button.setEnabled(bool(self.selected()))
