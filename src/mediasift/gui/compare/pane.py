"""One member of the group: its picture (or why there is none), its name and its decision.

A video's pane shows its poster in the picture views and its frames in the video view; the
video view also gives it a line on its part in the group (``set_role``), such as "sound only".
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QImage, QMouseEvent
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import MemberInfo
from mediasift.gui.compare.picture import PictureView
from mediasift.gui.flow import ElidedLabel
from mediasift.gui.i18n import isolate_in_rtl, tr
from mediasift.gui.reasons import member_reason

PANE_MIN_WIDTH = 240
"""Narrow enough for two files side by side in a window 1,000 pixels wide."""
PICTURE_MIN_HEIGHT = 110
"""A picture is never squeezed below this: a low window scrolls the page instead."""

# The badge carries a sign as well as a colour, so it reads without colour too. The focus
# frame is thicker, not only another colour; its margin keeps every pane's inside the same
# size, so the pictures of current and other panes fit alike.
_STYLE = """
#comparePane { border: 1px solid palette(mid); margin: 2px; border-radius: 4px; }
#comparePane[current="true"] { border: 3px solid palette(highlight); margin: 0px; }
#decisionBadge { font-weight: bold; padding: 2px 6px; border-radius: 3px; }
#decisionBadge[decision="keep"] { background: #d7f0dc; color: #14532d; }
#decisionBadge[decision="remove"] { background: #fbdcdc; color: #7a1010; }
#decisionBadge[decision="undecided"] { background: #ececec; color: #333333; }
#paneRole[warn="true"] {
    font-weight: bold; background: #fff1c2; color: #5c3b00; padding: 2px 6px; border-radius: 3px;
}
"""

SHOWN_TYPES = frozenset({"image", "video"})  # files with a picture: a video shows a frame


def badge_text(decision: str | None, decided_by: str | None) -> str:
    """The decision as whole sentences people (and translators) read."""
    by_user = decided_by == "user"
    texts = {
        ("keep", False): tr("✓ Keep (suggested)"),
        ("keep", True): tr("✓ Keep (your choice)"),
        ("remove", False): tr("✗ Remove (suggested)"),
        ("remove", True): tr("✗ Remove (your choice)"),
    }
    return texts.get((decision or "undecided", by_user), tr("? Undecided"))


def not_shown_text(media_type: str) -> str:
    """Why a member that is not a picture has no picture in its pane."""
    if media_type == "audio":
        return tr("Sound files have no picture; compare the details below.")
    return tr("This file cannot be shown here.")


class MemberPane(QFrame):
    """A column of the compare row. ``pressed`` and ``clicked`` come from anywhere on it."""

    pressed = Signal()
    clicked = Signal()

    def __init__(self, member: MemberInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("comparePane")
        self.setMinimumWidth(PANE_MIN_WIDTH)
        # Every pane takes an equal share whatever its texts say, so the pictures fit alike.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setStyleSheet(_STYLE)
        self.member = member

        # Names and paths are isolated right to left, so their dots and slashes stay put.
        self.name = QLabel(isolate_in_rtl(member.path.name))
        self.name.setObjectName("paneName")
        self.name.setToolTip(isolate_in_rtl(member.path.name))
        bold = self.name.font()
        bold.setBold(True)
        self.name.setFont(bold)
        self.folder = ElidedLabel(member.path.parent)
        self.folder.setObjectName("paneFolder")
        self.folder.setToolTip(isolate_in_rtl(member.path))
        # A long name is cut rather than widening the pane, as the folder is in its middle;
        # the tooltips and the table below have them whole.
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.badge = QLabel("")
        self.badge.setObjectName("decisionBadge")
        self.reason = QLabel("")
        self.reason.setObjectName("decisionReason")
        self.reason.setWordWrap(True)
        self.role = QLabel("")
        self.role.setObjectName("paneRole")
        self.role.setWordWrap(True)
        self.role.hide()

        self.picture = PictureView()
        self.message = QLabel(tr("Loading…"))
        self.message.setObjectName("paneMessage")
        self.message.setWordWrap(True)
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stack = QStackedWidget()
        if member.media_type in SHOWN_TYPES:
            self.stack.setMinimumHeight(PICTURE_MIN_HEIGHT)
        self.stack.addWidget(self.message)
        self.stack.addWidget(self.picture)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(self.name)
        layout.addWidget(self.folder)
        layout.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignLeading)
        layout.addWidget(self.role)
        layout.addWidget(self.reason)
        layout.addWidget(self.stack, 1)

        self.picture.pressed.connect(self.pressed)
        self.picture.clicked.connect(self.clicked)
        self.set_decision(member)
        if member.media_type not in SHOWN_TYPES:
            self.show_message(not_shown_text(member.media_type))

    # --- content ---

    def set_decision(self, member: MemberInfo) -> None:
        """Badge and reason from ``member``; the picture is left alone."""
        self.member = member
        self.badge.setText(badge_text(member.decision, member.decided_by))
        self.badge.setProperty("decision", member.decision or "undecided")
        self._restyle(self.badge)
        self.reason.setText(member_reason(member))
        self.reason.setVisible(bool(member.reason))

    def set_role(self, text: str, *, warn: bool = False, detail: str = "") -> None:
        """A line on the member's part in its group; ``warn`` makes it stand out, for a
        member that must be looked at before deciding. ``detail`` is its tooltip."""
        self.role.setText(text)
        self.role.setToolTip(detail)
        self.role.setProperty("warn", warn)
        self._restyle(self.role)
        self.role.setVisible(bool(text))

    def show_image(self, image: QImage) -> None:
        self.picture.set_image(image)
        self.stack.setCurrentWidget(self.picture)

    def show_message(self, text: str) -> None:
        self.picture.set_image(None)
        self.message.setText(text)
        self.stack.setCurrentWidget(self.message)

    @property
    def message_text(self) -> str:
        """The text shown instead of a picture, or "" while the picture is shown."""
        return "" if self.stack.currentWidget() is self.picture else self.message.text()

    def set_current(self, current: bool) -> None:
        self.setProperty("current", current)
        self._restyle(self)

    @property
    def is_current(self) -> bool:
        return bool(self.property("current"))

    # --- Qt events: the parts outside the picture are clickable too ---

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.pressed.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    @staticmethod
    def _restyle(widget: QWidget) -> None:
        """Apply a changed dynamic property to the style sheet."""
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()
