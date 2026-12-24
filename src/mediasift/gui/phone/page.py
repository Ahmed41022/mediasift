"""The Phone page: turn the phone page on, pair a phone, see who is connected, turn it off."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from mediasift.api import MediaSiftError
from mediasift.gui.common import WARNING_STYLE, clock, describe_error, when
from mediasift.gui.flow import WrapLabel
from mediasift.gui.i18n import isolate_in_rtl, tr
from mediasift.gui.phone import network, qr
from mediasift.gui.phone.service import IDLE, STOPPED, Phone, PhoneService
from mediasift.gui.worker import LibraryWorker

QUIET_ZONE = 4
"""Light modules around the symbol, without which a camera does not find it."""
WORDS_WIDTH = 320


class QrView(QWidget):
    """A QR code, dark on white whatever the theme, and never mirrored."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("phoneQr")
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.text = ""
        self.matrix: qr.Matrix = ()

    def show_text(self, text: str) -> None:
        if text == self.text:
            return
        self.text = text
        self.matrix = qr.encode(text)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        side = 7 * (len(self.matrix) + 2 * QUIET_ZONE) if self.matrix else 0
        return QSize(side, side)

    def paintEvent(self, _event: QPaintEvent) -> None:
        if not self.matrix:
            return
        modules = len(self.matrix) + 2 * QUIET_ZONE
        side = max(1, min(self.width(), self.height()) // modules)  # whole pixels: sharp edges
        painter = QPainter(self)
        painter.fillRect(QRect(0, 0, side * modules, side * modules), Qt.GlobalColor.white)
        for row, line in enumerate(self.matrix):
            for column, dark in enumerate(line):
                if dark:
                    x, y = (column + QUIET_ZONE) * side, (row + QUIET_ZONE) * side
                    painter.fillRect(x, y, side, side, Qt.GlobalColor.black)
        painter.end()


def _address_label(address: network.Address) -> str:
    if address.kind == network.HOTSPOT:
        name = tr("This PC's own hotspot")
    elif address.kind == network.VIRTUAL:
        name = tr("{name} (virtual adapter)", name=address.name)
    else:
        name = address.name
    return tr("{subject}: {detail}", subject=name, detail=address.ip)


class PhonePage(QWidget):
    """What the ``PhoneService`` is doing, and the buttons that change it."""

    def __init__(
        self, worker: LibraryWorker, service: PhoneService, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setObjectName("phonePage")
        self.worker = worker
        self.service = service
        self.addresses: list[network.Address] = []
        self._shown_phones: tuple[str, ...] | None = None
        self.disconnect_buttons: list[QPushButton] = []

        content = QWidget()
        layout = QVBoxLayout(content)
        self.about = self._label(
            "phoneAbout",
            tr(
                "Look through the groups and decide what to keep from your phone's browser. The "
                "phone can only look and decide: files are moved on this PC alone, with Apply."
            ),
        )
        self.notice = self._label("phoneNotice")
        self.notice.setStyleSheet(WARNING_STYLE)
        self.error = self._label("phoneError")
        self.error.setStyleSheet(WARNING_STYLE)
        for widget in (self.about, self.notice, self.error):
            layout.addWidget(widget)
        layout.addWidget(self._build_off())
        layout.addWidget(self._build_on())
        layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setObjectName("phoneScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        service.changed.connect(self._show)
        service.ticked.connect(self._show)
        worker.opened.connect(self._opened)
        self._show()

    # --- building ---

    def _label(self, name: str, text: str = "") -> QLabel:
        label = WrapLabel(text)
        label.setObjectName(name)
        label.setTextFormat(Qt.TextFormat.PlainText)  # some of it comes from a phone
        return label

    def _button(self, name: str, text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        return button

    def _build_off(self) -> QWidget:
        self.off = QWidget()
        layout = QVBoxLayout(self.off)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(
            self._label(
                "phoneNetwork",
                tr(
                    "Use it on your home Wi-Fi or on this PC's own hotspot, not on a public "
                    "network: the connection is not encrypted."
                ),
            )
        )
        layout.addWidget(
            self._label(
                "phoneFirewall",
                tr("Windows may ask once whether to allow it: allow it in private networks only."),
            )
        )
        self.no_network = self._label(
            "phoneNoNetwork",
            tr("This PC is not in a local network. Connect it to one, or turn on its hotspot."),
        )
        layout.addWidget(self.no_network)
        self.choice = QWidget()
        row = QHBoxLayout(self.choice)
        row.setContentsMargins(0, 0, 0, 0)
        title = QLabel(tr("Network:"))
        self.address_box = QComboBox()
        self.address_box.setObjectName("phoneAddress")
        self.address_box.activated.connect(self._address_chosen)
        title.setBuddy(self.address_box)
        row.addWidget(title)
        row.addWidget(self.address_box)
        row.addStretch(1)
        layout.addWidget(self.choice)
        self.on_button = self._button("phoneOn", tr("Turn on"))
        self.on_button.clicked.connect(self.turn_on)
        layout.addWidget(self.on_button)
        return self.off

    def _build_on(self) -> QWidget:
        self.on = QWidget()
        layout = QVBoxLayout(self.on)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._build_code())

        self.no_code = QWidget()
        waiting = QVBoxLayout(self.no_code)
        waiting.setContentsMargins(0, 0, 0, 0)
        self.no_code_text = self._label("phoneNoCode")
        self.another_button = self._button("phoneAnother", "")
        self.another_button.clicked.connect(self.service.new_code)
        waiting.addWidget(self.no_code_text)
        waiting.addWidget(self.another_button)
        layout.addWidget(self.no_code)

        self.phones_title = self._label("phonePhonesTitle")
        layout.addWidget(self.phones_title)
        self.phones_layout = QVBoxLayout()
        layout.addLayout(self.phones_layout)
        self.off_button = self._button("phoneOff", tr("Turn off"))
        self.off_button.clicked.connect(lambda: self.service.turn_off())
        layout.addWidget(self.off_button)
        return self.on

    def _build_code(self) -> QWidget:
        self.pairing = QWidget()
        layout = QHBoxLayout(self.pairing)
        layout.setContentsMargins(0, 0, 0, 0)
        self.qr = QrView()
        layout.addWidget(self.qr, 0, Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignTop)
        beside = QWidget()
        beside.setMinimumWidth(WORDS_WIDTH)  # or wrapped text is squeezed into a narrow column
        beside.setMaximumWidth(2 * WORDS_WIDTH)
        words = QVBoxLayout(beside)
        words.setContentsMargins(0, 0, 0, 0)
        words.addWidget(
            self._label(
                "phoneScan",
                tr("Point the phone's camera at the code, or open this address on the phone:"),
            )
        )
        self.url_label = self._label("phoneUrl")
        words.addWidget(self.url_label)
        words.addWidget(self._label("phoneType", tr("and type this code:")))
        self.code_label = self._label("phoneCode")
        font = self.code_label.font()
        font.setPointSizeF(font.pointSizeF() * 2)
        font.setBold(True)
        self.code_label.setFont(font)
        words.addWidget(self.code_label)
        for label in (self.url_label, self.code_label):
            label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
                | Qt.TextInteractionFlag.TextSelectableByKeyboard
            )
        self.time_label = self._label("phoneTime")
        words.addWidget(self.time_label)
        self.new_code_button = self._button("phoneNewCode", tr("New code"))
        self.new_code_button.clicked.connect(self.service.new_code)
        words.addWidget(self.new_code_button)
        words.addStretch(1)
        layout.addWidget(beside, 1, Qt.AlignmentFlag.AlignTop)
        layout.addStretch(1)
        return self.pairing

    # --- what the person does ---

    def refresh(self) -> None:
        """The window calls this when the page is shown: the networks may have changed."""
        if not self.service.on:
            self._read_addresses()
        self._show()

    def turn_on(self) -> None:
        index = self.address_box.currentIndex()
        seen = self.addresses[index].ip if 0 <= index < len(self.addresses) else None
        self._read_addresses()  # the networks may have changed since they were shown
        found = [address.ip for address in self.addresses]
        if seen is not None and seen not in found:
            # Never listen somewhere the person has not seen.
            self.error.setText(tr("The network changed. Check which one, then turn on again."))
            self._show()
            return
        host = seen or next(iter(found), None)
        if host is None:
            self._show()
            return
        try:
            self.service.turn_on(host)
        except (MediaSiftError, OSError) as exc:
            self.error.setText(
                tr("The phone page cannot be turned on: {reason}", reason=describe_error(exc))
            )
        else:
            self.error.clear()
        self._show()

    def _address_chosen(self, index: int) -> None:
        if 0 <= index < len(self.addresses):
            self.service.address = self.addresses[index].ip

    def _read_addresses(self) -> None:
        self.addresses = self.service.find_addresses()
        found = [address.ip for address in self.addresses]
        if self.service.address not in found:
            self.service.address = None
        self.address_box.clear()
        self.address_box.addItems([isolate_in_rtl(_address_label(a)) for a in self.addresses])
        if self.service.address is not None:
            self.address_box.setCurrentIndex(found.index(self.service.address))
        self.no_network.setVisible(not found)
        self.choice.setVisible(len(found) > 1)

    def _opened(self, _directory: object) -> None:
        self._show()

    # --- what is shown ---

    def _show(self) -> None:
        service = self.service
        on = service.on
        self.off.setVisible(not on)
        self.on.setVisible(on)
        self.error.setVisible(bool(self.error.text()) and not on)
        notices = {
            IDLE: tr("The phone page turned itself off: no phone used it for an hour."),
            STOPPED: tr("The phone page stopped working and was turned off."),
        }
        self.notice.setText(notices.get(service.notice or "", ""))
        self.notice.setVisible(not on and service.notice is not None)
        self.on_button.setEnabled(self.worker.directory is not None and bool(self.addresses))
        if on:
            phones = service.phones()
            self._show_code(bool(phones))
            self._show_phones(phones)
        else:
            self._shown_phones = None

    def _show_code(self, paired: bool) -> None:
        code = self.service.code()
        self.pairing.setVisible(code is not None)
        self.no_code.setVisible(code is None)
        if code is None:
            if self.service.code_void:
                text = tr("The code was given up after too many wrong tries.")
            elif paired:
                text = tr("A phone is connected. The code worked once and is gone.")
            else:
                text = tr("The code has run out.")
            self.no_code_text.setText(text)
            self.another_button.setText(tr("Connect another phone") if paired else tr("New code"))
            return
        self.qr.show_text(code.link)
        self.url_label.setText(isolate_in_rtl(self.service.url))
        self.code_label.setText(isolate_in_rtl(code.text))
        self.time_label.setText(
            tr("The code is good for {time} more.", time=clock(max(0.0, code.seconds)))
        )

    def _show_phones(self, listed: Sequence[Phone]) -> None:
        ids = tuple(phone.id for phone in listed)
        if ids == self._shown_phones:
            return  # rebuilding would take the focus away
        self._shown_phones = ids
        while (item := self.phones_layout.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.phones_title.setText(tr("Connected phones:") if listed else tr("No phone yet."))
        self.disconnect_buttons = []
        for phone in listed:
            self.phones_layout.addWidget(self._phone_row(phone))

    def _phone_row(self, phone: Phone) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        text = tr(
            "{name} at {address}, connected {time}",
            name=phone.name,
            address=phone.address,
            time=when(phone.paired_at),
        )
        layout.addWidget(self._label("phoneName", text), 1)
        button = self._button("phoneDisconnect", tr("Disconnect"))
        button.clicked.connect(lambda _checked=False, i=phone.id: self.service.disconnect_phone(i))
        self.disconnect_buttons.append(button)
        layout.addWidget(button)
        return row
