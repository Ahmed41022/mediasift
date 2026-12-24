"""Helpers for the Arabic tests: finding ``tr`` calls, reading a window's texts, and telling
an English sentence from the Latin bits an Arabic text may hold."""

from __future__ import annotations

import ast
import re
import string
from collections.abc import Iterable
from pathlib import Path

from PySide6.QtCore import QAbstractItemModel, QAbstractListModel, QModelIndex, Qt
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QGroupBox,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QWidget,
)

from mediasift.gui.flow import ElidedLabel
from mediasift.gui.i18n import strip_isolates

GUI_SOURCE = Path(__file__).resolve().parents[2] / "src" / "mediasift" / "gui"

# What Latin an Arabic text may hold, besides paths and file names the test names exactly:
_KEY = r"(?<![A-Za-z])(?:(?:Ctrl|Shift)\+)*(?:[A-Z]|Esc)(?![A-Za-z+])"  # K, Ctrl+Shift+Z, Esc
_SIZE = r"\b\d+(?:\.\d+)? (?:B|KiB|MiB|GiB|TiB)\b"  # 1.5 MiB, 812 B
_PRODUCT = r"\bMediaSift\b"
_ALLOWED = [re.compile(pattern) for pattern in (_KEY, _SIZE, _PRODUCT)]


def tr_calls(source: str, filename: str = "<source>") -> tuple[list[str], list[str]]:
    """The literal texts passed to ``tr`` in ``source``, and where a call passes anything else.

    A call is ``tr(...)`` or ``<anything>.tr(...)``, or the same with ``mark``, which marks the
    texts of a table that ``tr_marked`` translates later. A first argument that is not a plain
    string literal (a name, an f-string, a concatenation) is reported: such a text could not
    be checked against the catalogue.
    """
    texts: list[str] = []
    problems: list[str] = []
    for node in ast.walk(ast.parse(source, filename)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        if name not in ("tr", "mark"):
            continue
        first = node.args[0] if node.args else None
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            texts.append(first.value)
        else:
            problems.append(f"{filename}:{node.lineno}: {name}() without a string literal")
    return texts, problems


def gui_tr_calls() -> tuple[set[str], list[str]]:
    """Every literal passed to ``tr`` in the window's source, and the calls that are not."""
    texts: set[str] = set()
    problems: list[str] = []
    for path in sorted(GUI_SOURCE.rglob("*.py")):
        found, bad = tr_calls(path.read_text(encoding="utf-8"), str(path))
        texts.update(found)
        problems.extend(bad)
    return texts, problems


def placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name is not None}


def latin_left(text: str, allowed: Iterable[str] = ()) -> str:
    """The Latin words of ``text`` that are not a key name, a size, the product's name or
    one of the ``allowed`` strings (paths and file names). Empty when there are none."""
    rest = strip_isolates(text)
    for exact in sorted(allowed, key=len, reverse=True):
        rest = rest.replace(exact, " ")
    for pattern in _ALLOWED:
        rest = pattern.sub(" ", rest)
    return " ".join(re.findall(r"[A-Za-z]+", rest))


def model_texts(model: QAbstractItemModel) -> list[str]:
    """Display texts, tooltips and header texts of a table or list model."""
    found: list[str] = []
    display, tooltip = Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole
    rows = model.rowCount(QModelIndex())
    # A list model keeps columnCount private in Qt: it has one column.
    columns = 1 if isinstance(model, QAbstractListModel) else model.columnCount(QModelIndex())
    for row in range(rows):
        found.append(str(model.headerData(row, Qt.Orientation.Vertical, display) or ""))
        for column in range(columns):
            index = model.index(row, column)
            found.extend(str(model.data(index, role) or "") for role in (display, tooltip))
    for column in range(columns):
        found.append(str(model.headerData(column, Qt.Orientation.Horizontal, display) or ""))
    return found


def window_texts(window: QWidget) -> list[str]:
    """Every text a person can see in ``window`` and its children, shown now or not:
    titles, labels, buttons, group boxes, text fields, list and table cells and headers,
    menus and tooltips."""
    found = [window.windowTitle()]
    for widget in [window, *window.findChildren(QWidget)]:
        found.append(widget.toolTip())
        if isinstance(widget, ElidedLabel):
            found.append(widget.whole)  # what is shown is a piece of it, cut mid-word
        elif isinstance(widget, QLabel | QAbstractButton):
            found.append(widget.text())
        elif isinstance(widget, QGroupBox):
            found.append(widget.title())
        elif isinstance(widget, QPlainTextEdit):
            found.append(widget.toPlainText())
        elif isinstance(widget, QMenu):
            found.append(widget.title())
        if isinstance(widget, QAbstractItemView) and widget.model() is not None:
            found.extend(model_texts(widget.model()))
        for action in widget.actions():
            found.extend((action.text(), action.toolTip()))
    return [text for text in found if text]
