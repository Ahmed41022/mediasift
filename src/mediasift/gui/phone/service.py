"""The phone page's server, as the window keeps it.

It lives outside the pages, as ``RulesState`` does: a change of language makes the pages
again and must not lose the server, and closing the window must end it. Off until turned on,
and off again after an hour in which no paired phone asked anything.

Everything here runs on the GUI thread; the server's threads come in through a ``Bridge``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import Future
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal

from mediasift.api import MemberInfo
from mediasift.gui import i18n
from mediasift.gui.common import SOUND_KINDS, VIDEO_KINDS
from mediasift.gui.compare.video import role_text
from mediasift.gui.i18n import tr
from mediasift.gui.phone import network
from mediasift.gui.phone.bridge import Bridge, LibraryWork, Request
from mediasift.gui.reasons import member_reason
from mediasift.gui.soundtext import match_text
from mediasift.gui.worker import LibraryWorker
from mediasift.web import PhoneServer

IDLE_LIMIT = 3600.0
"""Seconds without a request of a paired phone after which the phone page turns itself off."""
TICK_MS = 1000
REREAD_MS = 1000
"""At most about once in this time is the page in front told that the phone decided."""

IDLE = "idle"  # why it turned off: nobody used it
STOPPED = "stopped"  # the server is no longer listening


def match_note(kind: str, member: MemberInfo) -> str:
    """How a file matched, as the window says it. Called on the server's threads."""
    if kind in SOUND_KINDS:
        return match_text(kind, member)[0]
    return role_text(kind, member)[0] if kind in VIDEO_KINDS else member.match_note


class Code(Protocol):
    @property
    def text(self) -> str: ...
    @property
    def link(self) -> str: ...
    @property
    def seconds(self) -> float: ...


class Phone(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def address(self) -> str: ...
    @property
    def paired_at(self) -> datetime: ...


class Server(Protocol):
    """What the window needs of ``mediasift.web.PhoneServer``."""

    @property
    def running(self) -> bool: ...
    @property
    def url(self) -> str: ...
    @property
    def idle_seconds(self) -> float: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def new_code(self) -> Code: ...
    def code(self) -> Code | None: ...
    def phones(self) -> Sequence[Phone]: ...
    def disconnect(self, phone_id: str) -> None: ...
    def set_language(self, code: str) -> None: ...


class ServerFactory(Protocol):
    def __call__(
        self,
        directory: Path,
        write: Callable[[LibraryWork], Future[Any]],
        *,
        host: str,
        language: str,
        reason: Callable[[MemberInfo], str] | None,
        note: Callable[[str, MemberInfo], str] | None,
        on_event: Callable[[str], None] | None,
    ) -> Server: ...


class PhoneService(QObject):
    """One phone server at a time, and what the Phone page shows of it."""

    changed = Signal()  # on or off, the code or the phones may be different
    ticked = Signal()  # a second passed while on
    writing = Signal()  # a decision of the phone is on its way to the library
    decided = Signal()  # the phone changed decisions; not more than about once a second

    def __init__(
        self,
        worker: LibraryWorker,
        factory: ServerFactory = PhoneServer,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.worker = worker
        self.factory = factory
        self.find_addresses: Callable[[], list[network.Address]] = network.addresses
        self.idle_limit = IDLE_LIMIT
        self.server: Server | None = None
        self.address: str | None = None  # the one chosen; None for the first of the list
        self.notice: str | None = None  # why it turned itself off
        self.code_void = False  # the last code was given up after wrong tries
        self._bridge: Bridge | None = None
        self._held: list[Request] = []
        self._holding = False
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)
        self._quiet_time = QTimer(self)
        self._quiet_time.setSingleShot(True)
        self._quiet_time.setInterval(REREAD_MS)
        self._quiet_time.timeout.connect(self._quiet_time_over)
        self._decided_again = False
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # --- on and off ---

    @property
    def on(self) -> bool:
        return self.server is not None

    def turn_on(self, host: str) -> None:
        """Listen at ``host`` and show a first code.

        Raises what the server raises when it cannot listen; then nothing is left behind.
        """
        directory = self.worker.directory
        if directory is None or self.server is not None:
            return
        bridge = Bridge(self)
        server: Server | None = None
        try:
            server = self.factory(
                directory,
                bridge.write,
                host=host,
                language=i18n.language(),
                reason=member_reason,
                note=match_note,
                on_event=bridge.event,
            )
            server.start()
            server.new_code()
        except BaseException:
            bridge.close()
            if server is not None:
                server.stop()
            raise
        self._bridge, self.server = bridge, server
        self.notice = None
        self.code_void = False
        self._timer.start()
        self.changed.emit()

    def turn_off(self, notice: str | None = None) -> None:
        """Stop listening and forget every phone. Safe to call when off.

        What has not started is refused first: a thread of the server that waits for it gets
        its answer at once, and ``stop`` does not wait for the window, which is in here.
        """
        server, bridge = self.server, self._bridge
        if server is None or bridge is None:
            return
        self.server = self._bridge = None
        self._timer.stop()
        self._quiet_time.stop()
        self._decided_again = False
        bridge.close()
        self._held.clear()
        server.stop()
        self.notice = notice
        self.changed.emit()

    def shutdown(self) -> None:
        """For a window that closes."""
        self.turn_off()

    # --- the server, for the page ---

    @property
    def url(self) -> str:
        return "" if self.server is None else self.server.url

    def code(self) -> Code | None:
        return None if self.server is None else self.server.code()

    def phones(self) -> Sequence[Phone]:
        return () if self.server is None else self.server.phones()

    def new_code(self) -> None:
        if self.server is not None:
            self.server.new_code()
            self.code_void = False
            self.changed.emit()

    def disconnect_phone(self, phone_id: str) -> None:
        if self.server is not None:
            self.server.disconnect(phone_id)
            self.changed.emit()

    def set_language(self, code: str) -> None:
        if self.server is not None:
            self.server.set_language(code)

    # --- what the server's threads bring ---

    def take(self, bridge: Bridge, request: Request) -> None:
        """A write the server asked for: queued for the library, or held while the person at
        the PC is being asked about files to move."""
        if bridge is not self._bridge or bridge.closed or request.future.done():
            request.refuse()
        elif self._holding:
            self._held.append(request)
        else:
            self._submit(request)

    def heard(self, bridge: Bridge, event: str) -> None:
        if bridge is not self._bridge:
            return  # of a server that was turned off
        if event == "decided":
            self._note_decided()
            return
        if event == "code_void":
            self.code_void = True
        self.changed.emit()

    def hold(self, holding: bool) -> None:
        """While True no decision of the phone reaches the library.

        Let go a moment later, so that what the person answered is queued first.
        """
        self._holding = holding
        if not holding:
            QTimer.singleShot(0, self, self._release)

    def _release(self) -> None:
        bridge = self._bridge
        if bridge is None or self._holding:
            return
        held, self._held = self._held, []
        for request in held:
            self.take(bridge, request)

    def _submit(self, request: Request) -> None:
        self.worker.submit(
            tr("Saving a decision from the phone"),
            request.run,
            on_error=request.refuse,  # the library is not open
            quiet=True,
        )
        self.writing.emit()  # after queuing: what is read from now on sees the decision

    def _note_decided(self) -> None:
        if self._quiet_time.isActive():
            self._decided_again = True
        else:
            self._quiet_time.start()
            self.decided.emit()

    def _quiet_time_over(self) -> None:
        if self._decided_again:
            self._decided_again = False
            self._note_decided()

    def _tick(self) -> None:
        if self.server is None:
            return
        if not self.server.running:
            self.turn_off(STOPPED)
        elif self.server.idle_seconds >= self.idle_limit:
            self.turn_off(IDLE)
        else:
            self.ticked.emit()
