"""What lets a page be narrow: rows that wrap to the next line, and paths that can be broken.

A row of buttons in a box layout can be no narrower than all of them together, and a label can
be no narrower than its longest word, which for a path is the whole path. Either one then holds
the whole window wider than a small laptop's screen.
"""

from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt
from PySide6.QtGui import (
    QContextMenuEvent,
    QGuiApplication,
    QKeyEvent,
    QKeySequence,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QLabel,
    QLayout,
    QLayoutItem,
    QMenu,
    QSizePolicy,
    QStyle,
    QWidget,
)

from mediasift.gui.i18n import isolate_in_rtl, tr

LONG_WORD = 24
"""A word this long gets places where a line may break inside it."""
UNBROKEN = 32
"""A run with no such place is cut after this many characters."""

_ZERO_WIDTH_SPACE = "\u200b"
_AFTER_SEPARATOR = re.compile(r"([\\/_.\-]+)(?=[^\\/_.\-])")
_TOO_LONG = re.compile(rf"([^\s\u200b]{{{UNBROKEN}}})(?=[^\s\u200b])")
_WORD = re.compile(rf"\S{{{LONG_WORD},}}")
_INVISIBLE = re.compile("[\u200b\u2066-\u2069]")
"""The places to break, and the marks around a path on an Arabic line. Not the marks U+200E and
U+200F: Arabic systems put those in the names of files."""


def breakable(text: str) -> str:
    """``text`` with invisible places to break its long words: after ``\\ / _ . -``, and in a
    run that has none of these."""

    def opened(word: re.Match[str]) -> str:
        parts = _AFTER_SEPARATOR.sub(rf"\1{_ZERO_WIDTH_SPACE}", word[0])
        return _TOO_LONG.sub(rf"\1{_ZERO_WIDTH_SPACE}", parts)

    return _WORD.sub(opened, text)


class WrapLabel(QLabel):
    """A label that wraps, paths and long names included. ``text()`` is the text as it was
    given, without the places to break. So is what a person copies: a path with invisible
    characters in it would name no file."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWordWrap(True)
        self._given = ""
        self.setText(text)

    def setText(self, text: str) -> None:
        self._given = text
        super().setText(breakable(text))

    def text(self) -> str:
        return self._given

    def copy_selection(self) -> None:
        """Put the selected words on the clipboard as they are meant."""
        QGuiApplication.clipboard().setText(_INVISIBLE.sub("", self.selectedText()))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self.hasSelectedText() and event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selection()
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        """Qt's own menu would copy the invisible characters too."""
        if not self.hasSelectedText():
            event.ignore()
            return
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.addAction(tr("Copy")).triggered.connect(self.copy_selection)
        menu.popup(event.globalPos())


class Notice(WrapLabel):
    """A line that is only there while it says something: an empty label still takes a line
    and a gap in its layout. Give it to a layout before it has anything to say."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("", parent)
        self.hide()

    def setText(self, text: str) -> None:
        super().setText(text)
        # Never shown before it has a parent: that would open it as a window of its own.
        self.setVisible(bool(text) and self.parentWidget() is not None)


class ElidedLabel(QLabel):
    """A path on one line that loses its middle, not its end, when there is no room: the end is
    what tells copies in different folders apart. The tooltip should have it whole."""

    def __init__(self, path: object, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._whole = str(path)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._fit()

    @property
    def whole(self) -> str:
        """The path as it would read with room for all of it."""
        return isolate_in_rtl(self._whole)

    def _fit(self) -> None:
        room = self.contentsRect().width()
        shown = self.fontMetrics().elidedText(self._whole, Qt.TextElideMode.ElideMiddle, room)
        self.setText(isolate_in_rtl(shown))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._fit()


class FlowLayout(QLayout):
    """Widgets side by side, going on to the next line when the width runs out. In a
    right-to-left window each line starts at the right."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self.setContentsMargins(0, 0, 0, 0)

    # --- what QLayout asks for ---

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._place(QRect(0, 0, width, 0), move=False)

    def sizeHint(self) -> QSize:
        """All on one line, as a box layout would ask."""
        shown = [item.sizeHint() for item in self._items if not item.isEmpty()]
        width = sum(size.width() for size in shown) + self.spacing() * max(0, len(shown) - 1)
        return self._with_margins(width, max((size.height() for size in shown), default=0))

    def minimumSize(self) -> QSize:
        """One widget on a line: the widest of them is all that is needed."""
        sizes = [item.minimumSize() for item in self._items if not item.isEmpty()]
        return self._with_margins(
            max((size.width() for size in sizes), default=0),
            max((size.height() for size in sizes), default=0),
        )

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._place(rect, move=True)

    # --- placing ---

    def _with_margins(self, width: int, height: int) -> QSize:
        margins = self.contentsMargins()
        return QSize(
            width + margins.left() + margins.right(), height + margins.top() + margins.bottom()
        )

    def _place(self, rect: QRect, *, move: bool) -> int:
        """Lay the widgets out in ``rect``, or only work out the height that takes."""
        inner = rect.marginsRemoved(self.contentsMargins())
        gap = max(0, self.spacing())
        parent = self.parentWidget()
        direction = Qt.LayoutDirection.LeftToRight if parent is None else parent.layoutDirection()
        x, y, line = inner.x(), inner.y(), 0
        for item in self._items:
            if item.isEmpty():
                continue  # hidden
            size = item.sizeHint().boundedTo(QSize(inner.width(), 16_777_215))
            size = size.expandedTo(item.minimumSize())
            if line and x + size.width() > inner.x() + inner.width():
                x, y, line = inner.x(), y + line + gap, 0
            if move:
                place = QRect(QPoint(x, y), size)
                item.setGeometry(QStyle.visualRect(direction, inner, place))
            x += size.width() + gap
            line = max(line, size.height())
        return y + line - rect.y() + self.contentsMargins().bottom()
