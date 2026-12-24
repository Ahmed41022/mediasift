"""The web server of the phone page: sockets, limits, and the switch on the PC.

``PhoneServer`` listens on one private address of this computer, answers private addresses only,
and forgets every phone when it stops. Each connection carries one request and has a thread of
its own; how many there may be, from everyone and from one address, is limited, and so is the
time each may take. No thread outlives ``stop`` by more than the picture it is decoding.

The log says that something happened, never a code, a token, a path or an address asked for.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import socketserver
import sys
import threading
import time
import traceback
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from importlib import resources
from pathlib import Path
from typing import Any

from mediasift.api import MediaSiftError, MemberInfo
from mediasift.web.auth import PairedPhone, Pairing, PairingCode, steady_clock
from mediasift.web.errors import Dropped, Refused
from mediasift.web.pictures import Pictures
from mediasift.web.request import Wire, read_request
from mediasift.web.routes import PAGE, Answer, PhoneApi, error_answer
from mediasift.web.waiting import LibraryReader, LibraryWriter, Write

log = logging.getLogger(__name__)

DEFAULT_PORT = 8765
MORE_PORTS = 10
"""How many ports after the wanted one are tried before the system chooses one."""

_LOCAL = tuple(
    ipaddress.IPv4Network(network)
    for network in (
        "127.0.0.0/8",  # this computer
        "10.0.0.0/8",  # RFC 1918
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",  # link-local
    )
)
_LANGUAGE = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})?")

_HEADERS = (
    "Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; "
    "img-src 'self' blob:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'",
    "X-Content-Type-Options: nosniff",
    "Referrer-Policy: no-referrer",
    "Cross-Origin-Resource-Policy: same-origin",
    "Cache-Control: no-store",
    "Connection: close",
)


class PhoneServerError(MediaSiftError):
    """The phone page cannot be switched on, or is off."""


@dataclass(frozen=True, slots=True)
class Limits:
    """Seconds and numbers. Tests use shorter ones."""

    reading: float = 10.0  # for a whole request to arrive
    sending: float = 30.0  # for a whole answer to be taken
    library: float = 10.0  # for the reading library to answer
    saving: float = 4.0  # for a decision to begin
    picture: float = 20.0  # for a place among the pictures being decoded
    stopping: float = 1.5  # for all threads to end
    connections: int = 48
    connections_each: int = 16  # for one address; a browser opens six


def is_local(address: str) -> bool:
    """Whether an address is of this computer or a private network (IPv4, written plainly)."""
    try:
        found = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    return any(found in network for network in _LOCAL)


class PhoneServer:
    """The phone page, off until ``start``. Every method may be called from any thread.

    ``write`` runs work on the thread that owns the writing library and returns its future.
    ``reason`` says why a file is kept or removed in the language in use, and ``note``, given the
    kind of the group, how the file matched. Both are called on threads of the server, and so is
    ``on_event``, which hears ``"paired"``, ``"left"``, ``"code_void"`` and ``"decided"``.
    """

    limits = Limits()
    clock: Callable[[], float] = staticmethod(steady_clock)

    def __init__(
        self,
        directory: Path,
        write: Write,
        *,
        host: str,
        port: int = DEFAULT_PORT,
        language: str = "en",
        reason: Callable[[MemberInfo], str] | None = None,
        note: Callable[[str, MemberInfo], str] | None = None,
        on_event: Callable[[str], None] | None = None,
    ) -> None:
        self._directory = directory
        self._write = write
        self._host = host
        self._port = port
        self._reason = reason if reason is not None else _stored_reason
        self._note = note if note is not None else _stored_note
        self._on_event = on_event
        self._language = "en"
        self._life = threading.RLock()
        self._run: _Run | None = None
        self.set_language(language)

    def start(self) -> None:
        """Listen, on another port when the wanted one is taken. Raises ``PhoneServerError``.

        Does nothing when it is on already. Every start is a new beginning: no phone is paired
        and there is no code.
        """
        with self._life:
            if self._run is None:
                self._run = _Run(self, self._directory, self._write, self._host, self._port)
                log.info("the phone page is on")

    def stop(self) -> None:
        """Stop listening, end every thread and forget every phone. Safe to call twice."""
        with self._life:
            run, self._run = self._run, None
            if run is not None:
                run.stop()
                log.info("the phone page is off")

    @property
    def running(self) -> bool:
        return self._run is not None

    @property
    def url(self) -> str:
        """The address of the page, such as ``http://192.168.1.20:8765/``; empty when off."""
        run = self._run
        return "" if run is None else f"http://{run.authority}/"

    def new_code(self) -> PairingCode:
        """A new code to pair one phone with. The earlier one is void."""
        run = self._run
        if run is None:
            raise PhoneServerError("the phone page is off")
        return run.shown(run.pairing.new_code())

    def code(self) -> PairingCode | None:
        """The code that is good now; None when it was used, is too old, or was guessed at."""
        run = self._run
        code = None if run is None else run.pairing.code()
        return None if run is None or code is None else run.shown(code)

    def phones(self) -> tuple[PairedPhone, ...]:
        run = self._run
        return () if run is None else run.pairing.phones()

    def disconnect(self, phone_id: str) -> None:
        """Forget a phone. A decision of it that still waits is not saved."""
        run = self._run
        if run is not None:
            run.pairing.forget(phone_id)

    def set_language(self, code: str) -> None:
        """The language of the page from its next loading on."""
        self._language = code if _LANGUAGE.fullmatch(code) else "en"

    @property
    def language(self) -> str:
        return self._language

    @property
    def idle_seconds(self) -> float:
        """Since the last request of a paired phone, or since the start; 0 when off."""
        run = self._run
        return 0.0 if run is None else run.pairing.idle_seconds()

    def why(self, member: MemberInfo) -> str:
        return self._reason(member)

    def how(self, kind: str, member: MemberInfo) -> str:
        return self._note(kind, member)

    def tell(self, event: str) -> None:
        """Pass an event on. What goes wrong there is no reason to fail a phone's request."""
        if self._on_event is None:
            return
        try:
            self._on_event(event)
        except Exception as exc:  # noqa: BLE001 - somebody else's code
            log.warning("the event %s was not taken: %s", event, _where(exc))


def _stored_reason(member: MemberInfo) -> str:
    return member.reason


def _stored_note(_kind: str, member: MemberInfo) -> str:
    return member.match_note


class _Run:
    """Everything that exists between one ``start`` and its ``stop``."""

    def __init__(
        self, server: PhoneServer, directory: Path, write: Write, host: str, port: int
    ) -> None:
        limits = server.limits
        self.limits = limits
        self.stopping = threading.Event()
        self.pairing = Pairing(clock=server.clock)
        self._reader = LibraryReader(directory, limits.library, self.stopping)
        if not is_local(host):
            raise PhoneServerError(f"{host} is not an address of a private network")
        if not 0 <= port <= 65535:
            raise PhoneServerError(f"{port} is not a port")
        files = _page_files()
        self._listener = _listen(self, host, port)
        self.authority = self._listener.authority
        self._api = PhoneApi(
            self.pairing,
            self._reader,
            LibraryWriter(write, limits.saving, self.stopping),
            Pictures(limits.picture, self.stopping),
            files,
            server.why,
            server.how,
            server.tell,
            lambda: server.language,
        )
        self._lock = threading.Lock()
        self._open: dict[socket.socket, tuple[str, threading.Thread]] = {}
        self._thread = threading.Thread(
            target=self._listener.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="mediasift-phone-server",
            daemon=True,
        )
        try:
            self._reader.start()
        except Exception as exc:
            self._reader.stop()
            self._listener.server_close()
            raise PhoneServerError(f"the library cannot be read: {exc}") from exc
        self._thread.start()

    def shown(self, code: tuple[str, float]) -> PairingCode:
        text, seconds = code
        return PairingCode(text, f"http://{self.authority}/#{text}", seconds)

    def stop(self) -> None:
        """Tell every thread to end and give them a moment to do so.

        None of them waits for anything longer than a tenth of a second without looking.
        """
        ends = time.monotonic() + self.limits.stopping
        self.stopping.set()
        self.pairing.forget_everything()
        self._listener.shutdown()
        self._listener.server_close()
        self._reader.stop()
        with self._lock:
            threads = [thread for _, thread in self._open.values()]
        for thread in (self._thread, self._reader.thread, *threads):
            if thread is not threading.current_thread():
                thread.join(max(0.0, ends - time.monotonic()))

    # --- connections ---

    def admit(self, connection: socket.socket, address: str) -> None:
        """Give a new connection its thread, or close it when there are too many."""
        thread = threading.Thread(
            target=self._serve, args=(connection, address), name="mediasift-phone", daemon=True
        )
        with self._lock:
            each = Counter(known for known, _ in self._open.values())
            full = (
                len(self._open) >= self.limits.connections
                or each[address] >= self.limits.connections_each
            )
            if not full:
                self._open[connection] = (address, thread)
        if full:
            connection.close()
            return
        try:
            thread.start()
        except RuntimeError:  # the system has no more threads to give
            self._release(connection)

    def _release(self, connection: socket.socket) -> None:
        with self._lock:
            self._open.pop(connection, None)
            connection.close()

    def _serve(self, connection: socket.socket, address: str) -> None:
        try:
            self._exchange(Wire(connection, self.limits.reading, self.stopping), address)
        except Dropped:
            pass
        except Exception as exc:  # noqa: BLE001 - the last net: no traceback, no stuck client
            log.warning("a connection of the phone page failed: %s", _where(exc))
        finally:
            self._release(connection)

    def _exchange(self, wire: Wire, address: str) -> None:
        """One request, one answer."""
        try:
            request = read_request(wire, self.authority)
        except Refused as refused:
            wire.send(render(error_answer(refused)), self.limits.sending)
            wire.linger()
            return
        try:
            answer = self._api.answer(request, address, wire.gone)
        except Refused as refused:
            answer = error_answer(refused)
        except Dropped:
            raise
        except Exception as exc:  # noqa: BLE001 - told to the log without its message
            log.warning("a request of a phone failed: %s", _where(exc))
            answer = error_answer(Refused("failed"))
        wire.send(render(answer), self.limits.sending)


def render(answer: Answer) -> bytes:
    """The bytes of an answer."""
    lines = [
        f"HTTP/1.1 {answer.status} {HTTPStatus(answer.status).phrase}",
        f"Content-Type: {answer.type}",
        f"Content-Length: {len(answer.body)}",
        *_HEADERS,
    ]
    if answer.cookie is not None:
        lines.append(f"Set-Cookie: {answer.cookie}")
    return "\r\n".join([*lines, "", ""]).encode("ascii") + answer.body


class _Listener(socketserver.TCPServer):
    """The listening socket. ``http.server`` is not used: see ``request``."""

    # On Linux this only skips the wait after a stop; on Windows it would let another program
    # listen on the same port, so there the socket asks for the opposite.
    allow_reuse_address = sys.platform != "win32"
    request_queue_size = 32

    def __init__(self, run: _Run, host: str, port: int) -> None:
        self._run = run
        super().__init__((host, port), socketserver.BaseRequestHandler)
        number = self.server_address[1]
        self.authority = str(host) if number == 80 else f"{host}:{number}"

    def server_bind(self) -> None:
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def verify_request(self, request: Any, client_address: Any) -> bool:
        return is_local(client_address[0])

    def process_request(self, request: Any, client_address: Any) -> None:
        self._run.admit(request, client_address[0])

    def handle_error(self, request: Any, client_address: Any) -> None:
        log.warning("a connection of the phone page was not taken")


def _listen(run: _Run, host: str, port: int) -> _Listener:
    """Listen on ``port`` or, when it is taken, on one near it, or on any."""
    near = range(port + 1, min(port + 1 + MORE_PORTS, 65536)) if port else ()
    problem: OSError | None = None
    for candidate in dict.fromkeys((port, *near, 0)):
        try:
            return _Listener(run, host, candidate)
        except OSError as exc:
            problem = exc
    raise PhoneServerError(f"cannot listen on {host}: {problem}") from problem


def _page_files() -> dict[str, bytes]:
    folder = resources.files("mediasift.web").joinpath("static")
    try:
        return {name: folder.joinpath(name).read_bytes() for name, _ in PAGE.values()}
    except OSError as exc:
        raise PhoneServerError("a file of the phone page is missing") from exc


def _where(exc: BaseException) -> str:
    """The kind of an error and the line it came from. Its message could hold a path."""
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return type(exc).__name__
    return f"{type(exc).__name__} in {frames[-1].name}, line {frames[-1].lineno}"
