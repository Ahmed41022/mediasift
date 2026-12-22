""" "Why?": what was decided about each file of a group, by whom, and what the rules say.

``why_lines`` turns ``Library.explain_group`` into short lines of text; ``WhyPanel`` shows them
in one text that scrolls by keyboard, so that a group of hundreds of files is as light as one of
two. The rules that decided come first and say so in words, then what else spoke for the same
file, then what spoke for the other one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from math import fsum

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QPalette, QTextBlockFormat, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import AUDIO_TAGS, BURST, VIDEO_CLIP, FileExplanation, RuleEffect
from mediasift.gui.compare.pane import badge_text
from mediasift.gui.i18n import is_right_to_left, isolate_in_rtl, rule_title, tr
from mediasift.gui.reasons import member_reason, reason_text

MOST_FILES = 300
"""Files explained before "and N more"."""
INDENT = 24
"""Pixels for each step to the right, or to the left in Arabic."""
_SAME = 1e-9

NOTE, FILE, FOLDER, TEXT, HEADING, DECIDED, RULE = (
    "note",
    "file",
    "folder",
    "text",
    "heading",
    "decided",
    "rule",
)


@dataclass(frozen=True, slots=True)
class Line:
    """A line of the panel. ``style`` is how it looks; what it means is all in ``text``."""

    style: str
    text: str


# --- the texts ----------------------------------------------------------------------------


def why_lines(kind: str, files: Sequence[FileExplanation]) -> list[Line]:
    """Everything the panel says about a group: notes on the whole, then the kept file first."""
    lines = [Line(NOTE, text) for text in _notes(kind, files)]
    ordered = sorted(files, key=lambda file: not file.keeper)
    by_id = {file.file_id: file for file in files}
    for file in ordered[:MOST_FILES]:
        lines += _about(file, by_id)
    hidden = len(ordered) - MOST_FILES
    if hidden > 0:
        lines.append(Line(NOTE, tr("and {count} more", count=hidden)))
    return lines


def _notes(kind: str, files: Sequence[FileExplanation]) -> list[str]:
    """What holds for the whole group: why nothing is suggested, or that it is out of date."""
    notes = []
    if kind == BURST:
        notes.append(
            tr(
                "Nothing in a burst is ever suggested for removal. The rules only say which shot "
                "looks best; the rest is up to you."
            )
        )
    elif kind == VIDEO_CLIP:
        notes.append(
            tr(
                "The full video is kept, and no clip is ever suggested for removal: it may be the "
                "only cut somebody wants. You decide about the clips."
            )
        )
    elif kind == AUDIO_TAGS:
        notes.append(
            tr(
                "Nothing is suggested here: only the tags of these files are alike, and their "
                "sound was not found to be the same. Listen, then decide."
            )
        )
        return notes
    if all(file.decision is None for file in files):
        notes.append(
            tr('Nothing was suggested for this group yet. Press "{button}".', button=tr("Suggest"))
        )
    if any(file.outdated for file in files):
        notes.append(
            tr(
                "A new suggestion would differ: the rules, the files or your decisions changed "
                'since this one was made. Press "{button}" to make a new one.',
                button=tr("Suggest"),
            )
        )
    return notes


def _about(file: FileExplanation, files: Mapping[int, FileExplanation]) -> list[Line]:
    lines = [
        Line(
            FILE, f"{isolate_in_rtl(file.path.name)}   {badge_text(file.decision, file.decided_by)}"
        ),
        Line(FOLDER, isolate_in_rtl(file.path.parent)),
    ]
    if file.reason:
        lines.append(Line(TEXT, member_reason(file)))
    if file.outdated:
        lines.append(Line(TEXT, tr("Out of date: a new suggestion would differ for this file.")))
    other = None if file.compared_with is None else files.get(file.compared_with)
    return lines if other is None else lines + _comparison(file, other)


def _comparison(file: FileExplanation, other: FileExplanation) -> list[Line]:
    """What the rules say about ``file`` beside the one it is compared with."""
    # The names of copies are often the same: only the folder tells which one is meant.
    same_name = other.path.name == file.path.name
    name = str(other.path) if same_name else other.path.name
    if file.keeper:
        heading = tr("Compared with {name}, the best of the others:", name=name)
    elif other.decision == "keep":
        heading = tr("Compared with the kept file, {name}:", name=name)
    else:
        heading = tr("Compared with {name}, the one to keep by the rules:", name=name)
    lines = [Line(HEADING, heading)]
    if not file.rules:
        return [*lines, Line(RULE, tr("No rule tells the two apart."))]

    this, that = tr("this file"), _called(file, other)
    winner = next((rule.ahead for rule in file.rules if rule.decided), None)
    if winner is None:
        lines.append(Line(RULE, _undecided(file.rules, this, that)))
        winner = file.keeper  # nothing was won: the file that is kept comes first
    decided = [rule for rule in file.rules if rule.decided]
    also = _not_said([r for r in file.rules if not r.decided and r.ahead is winner], decided)
    against = _not_said([r for r in file.rules if not r.decided and r.ahead is not winner], ())
    first, second = (this, that) if winner else (that, this)
    if decided:
        lines.append(Line(HEADING, tr("This decided, for {file}:", file=first)))
        lines += _rules(decided, file, other, DECIDED)
    if also:
        text = tr("Also for {file}:", file=first) if decided else tr("For {file}:", file=first)
        lines.append(Line(HEADING, text))
        lines += _rules(also, file, other, RULE)
    if against:
        lines.append(Line(HEADING, tr("For {file}:", file=second)))
        lines += _rules(against, file, other, RULE)
    return lines


def _not_said(rules: Iterable[RuleEffect], before: Iterable[RuleEffect]) -> list[RuleEffect]:
    """``rules`` without those whose reason was given ``before`` them, or by one of themselves.

    Two rules can look at one fact, and one may join what others say ("higher resolution (…),
    sharper"). Once is enough.
    """
    said = [rule.reason for rule in before]
    left = []
    for rule in rules:
        if rule.reason and any(f", {rule.reason}, " in f", {earlier}, " for earlier in said):
            continue
        said.append(rule.reason)
        left.append(rule)
    return left


def _called(file: FileExplanation, other: FileExplanation) -> str:
    """How the lines about ``file`` call the other one."""
    return (
        tr("the kept file")
        if not file.keeper and other.decision == "keep"
        else tr("the other file")
    )


def _undecided(rules: Iterable[RuleEffect], this: str, that: str) -> str:
    """Said where no rule decided: the file is kept for the reason given above, or by a tie."""
    lead = fsum(rule.counted if rule.ahead else -rule.counted for rule in rules)
    if abs(lead) <= _SAME:
        return tr("The rules weigh the same for both files.")
    return tr("By the rules alone, {file} would come first.", file=this if lead > 0 else that)


def _rules(
    rules: Iterable[RuleEffect], file: FileExplanation, other: FileExplanation, style: str
) -> list[Line]:
    """One line for each rule: its name and what speaks for the file it prefers."""
    lines = []
    for rule in rules:
        text = rule_title(rule.code, rule.title)
        if rule.reason:
            reason = reason_text(rule.reason, file.path if rule.ahead else other.path)
            # "Lossless: lossless (FLAC)" would say it twice.
            again = rule.reason.casefold().startswith(rule.title.casefold())
            text = reason if again else tr("{subject}: {detail}", subject=text, detail=reason)
        lines.append(Line(style, text))
    return lines


# --- the panel ----------------------------------------------------------------------------


class WhyPanel(QFrame):
    """The lines about one group. ``closed`` is asked for by the button; the page has the keys."""

    closed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("whyPanel")
        self.title = QLabel(tr("Why these decisions?"))
        self.title.setObjectName("whyTitle")
        bold = self.title.font()
        bold.setBold(True)
        self.title.setFont(bold)
        self.text = QTextBrowser()
        self.text.setObjectName("whyText")
        self.text.setOpenLinks(False)
        self.text.setUndoRedoEnabled(False)
        self.text.document().setIndentWidth(INDENT)
        self.close_button = QPushButton(tr("Close"))
        self.close_button.setObjectName("whyClose")
        self.close_button.setToolTip(tr("Back to the files (Esc or W)"))
        self.close_button.clicked.connect(self.closed)
        self.setFocusProxy(self.text)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.title)
        layout.addWidget(self.text, 1)
        layout.addLayout(buttons)

    def show_message(self, text: str) -> None:
        """A sentence instead of the files: they are being read, or cannot be."""
        self.show_lines([Line(NOTE, text)])

    def show_lines(self, lines: Iterable[Line]) -> None:
        self.text.clear()
        cursor = QTextCursor(self.text.document())
        cursor.beginEditBlock()
        for number, line in enumerate(lines):
            block, letters = self._look(line.style)
            if number:
                cursor.insertBlock(block, letters)
            else:
                cursor.setBlockFormat(block)
            cursor.insertText(line.text, letters)
        cursor.endEditBlock()
        self.text.moveCursor(QTextCursor.MoveOperation.Start)

    def _look(self, style: str) -> tuple[QTextBlockFormat, QTextCharFormat]:
        """Indents and weights. No meaning is in them alone, and none in a colour."""
        block, letters = QTextBlockFormat(), QTextCharFormat()
        rtl = is_right_to_left()
        block.setLayoutDirection(
            Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight
        )
        block.setIndent({HEADING: 1, DECIDED: 2, RULE: 2}.get(style, 0))
        block.setTopMargin({FILE: 14, NOTE: 4, HEADING: 4}.get(style, 0))
        if style in (FILE, DECIDED):
            letters.setFontWeight(QFont.Weight.Bold)
        if style == FILE:
            block.setBackground(self.palette().brush(QPalette.ColorRole.AlternateBase))
        return block, letters
