"""The About box: what this is, whose it is, what it promises and what it is made of."""

from __future__ import annotations

import sys
from importlib import metadata
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from mediasift import __version__
from mediasift.gui.i18n import isolate_left_to_right, tr
from mediasift.gui.icons import app_icon

NOTICES_FILE = "THIRD-PARTY-NOTICES.txt"
"""Written beside the program when it is packaged."""

_PARTS = (
    "PySide6-Essentials",
    "shiboken6",
    "Pillow",
    "numpy",
    "click",
    "rich",
    "platformdirs",
    "send2trash",
    "pi-heif",
    "rawpy",
)
"""The separate packages an installation with pip is made of, the main ones."""


def is_packaged() -> bool:
    """True in the program built to be installed, which carries its parts inside it."""
    return bool(getattr(sys, "frozen", False))


def notices_text() -> str:
    """The licences of what MediaSift is made of: the packaged program's own file, or, when
    installed with pip, the list of the separate packages."""
    if is_packaged():
        path = Path(sys.executable).parent / NOTICES_FILE
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return tr("The notices file is missing: {path}", path=path)
    lines = [
        tr(
            "MediaSift was installed as a {python} package. Its parts are separate packages, "
            "each with its own licence, which the package holds. The main ones are:",
            python="Python",
        ),
        "",
    ]
    for name in _PARTS:
        try:
            found = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue  # optional, or not used on this system
        lines.append(isolate_left_to_right(f"{name} {found}"))
    return "\n".join(lines)


class AboutDialog(QDialog):
    """Name, version, licence and promise; a button shows the notices inside the box."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aboutDialog")
        self.setWindowTitle(tr("About MediaSift"))
        icon = QLabel()
        icon.setObjectName("aboutIcon")
        icon.setPixmap(app_icon().pixmap(64, 64))
        name = QLabel("MediaSift")
        name.setObjectName("aboutName")
        big = name.font()
        if big.pointSizeF() > 0:
            big.setPointSizeF(big.pointSizeF() * 1.6)
        else:  # a font set in pixels has no size in points
            big.setPixelSize(round(big.pixelSize() * 1.6))
        big.setBold(True)
        name.setFont(big)
        layout = QVBoxLayout(self)
        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(name, 0, Qt.AlignmentFlag.AlignHCenter)
        for object_name, text in (
            ("aboutVersion", tr("Version {version}", version=__version__)),
            (
                "aboutLicence",
                tr("{licence} licence, Copyright {name}", licence="MIT", name="Ahmed Ragab"),
            ),
            (
                "aboutPromise",
                tr("Nothing is deleted directly, and everything stays on this computer."),
            ),
            (
                "aboutParts",
                tr(
                    "MediaSift uses {qt} and {pyside} under the {licence} version 3, and "
                    "other free software.",
                    qt="Qt",
                    pyside="PySide6",
                    licence="GNU Lesser General Public License (LGPL)",
                ),
            ),
        ):
            label = QLabel(text)
            label.setObjectName(object_name)
            label.setWordWrap(True)
            label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            layout.addWidget(label)

        self.notices = QPlainTextEdit()
        self.notices.setObjectName("aboutNotices")
        self.notices.setReadOnly(True)
        self.notices.hide()
        layout.addWidget(self.notices, 1)

        buttons = QDialogButtonBox()
        self.notices_button = QPushButton(tr("Licences and notices"))
        self.notices_button.setObjectName("aboutShowNotices")
        self.notices_button.clicked.connect(self.show_notices)
        buttons.addButton(self.notices_button, QDialogButtonBox.ButtonRole.ActionRole)
        self.close_button = QPushButton(tr("Close"))
        self.close_button.setObjectName("aboutClose")
        self.close_button.clicked.connect(self.reject)
        buttons.addButton(self.close_button, QDialogButtonBox.ButtonRole.RejectRole)
        layout.addWidget(buttons)
        self.resize(460, 320)

    def show_notices(self) -> None:
        self.notices.setPlainText(notices_text())
        self.notices.show()
        self.notices_button.setEnabled(False)
        self.resize(max(self.width(), 620), max(self.height(), 500))
