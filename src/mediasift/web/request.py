"""Reading one HTTP request from a socket that may belong to anybody.

A small, strict reader instead of ``http.server``'s: that one waits as long as bytes trickle in,
takes a hundred headers of 64 KB, mends broken lines by guessing, and names the version of Python
in its answers. Here everything has one time limit and one size limit, and what is not plainly
right is refused. The addresses of the page need no escapes, so ``%``, ``\\``, spaces and anything
that is not ASCII are refused in them before they are looked up.
"""

from __future__ import annotations

import json
import re
import socket
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any, TypeVar

from mediasift.web.errors import Dropped, Refused

T = TypeVar("T")

HEAD_BYTES = 16 * 1024
BODY_BYTES = 64 * 1024
MOST_HEADERS = 60

_REQUEST_LINE = re.compile(rb"([A-Z]{1,10}) ([!-~]{1,2048}) HTTP/1\.[01]")
_HEADER = re.compile(rb"([!#$%&'*+.^_`|~0-9A-Za-z-]+):[ \t]*([ -~\t\x80-\xff]*?)[ \t]*")
_TARGET = re.compile(r"(/[A-Za-z0-9/._-]*)(?:\?([A-Za-z0-9_.&=-]*))?")
_JSON_TYPE = re.compile(r"application/json(?:[ \t]*;[ \t]*charset=\"?utf-8\"?)?", re.IGNORECASE)

_MOMENT = 0.1  # seconds between two looks at whether the server stops
_LINGER_SECONDS = 1.0
_LINGER_BYTES = 1024 * 1024


class Wire:
    """A connected socket with one time limit for all that is read from it.

    It never waits longer than a moment without a look at ``stopping``. Closing a socket under a
    thread that waits for it is no way to wake it: Windows does not notice ``shutdown``, and after
    ``close`` the number of the socket may already mean another one.
    """

    def __init__(
        self, connection: socket.socket, seconds: float, stopping: threading.Event
    ) -> None:
        self._socket = connection
        self._ends = time.monotonic() + seconds
        self._stopping = stopping

    def receive(self, most: int = 4096) -> bytes:
        """The next bytes. Raises ``Dropped`` when the other side is gone or too slow."""
        data = self._patiently(lambda: self._socket.recv(most), self._ends)
        if not data:
            raise Dropped
        return data

    def send(self, data: bytes, seconds: float) -> None:
        """Send everything within ``seconds`` in all, or raise ``Dropped``."""
        ends = time.monotonic() + seconds
        left = memoryview(data)
        while left:
            left = left[self._patiently(partial(self._socket.send, left), ends) :]

    def _patiently(self, work: Callable[[], T], ends: float) -> T:
        """Do ``work`` with the socket until it does something or the time ``ends`` has come."""
        while not self._stopping.is_set():
            left = ends - time.monotonic()
            if left <= 0:
                break
            try:
                self._socket.settimeout(min(left, _MOMENT))
                return work()
            except TimeoutError:
                continue
            except OSError:
                break
        raise Dropped

    def linger(self) -> None:
        """Take in what a refused client is still sending, for a moment.

        Closing a socket with bytes unread resets the connection, and the client may then lose
        the answer that says why it was refused.
        """
        self._ends = time.monotonic() + _LINGER_SECONDS
        taken = 0
        try:
            self._socket.shutdown(socket.SHUT_WR)
            while taken < _LINGER_BYTES:
                taken += len(self.receive(65536))
        except (Dropped, OSError):
            return

    def gone(self) -> bool:
        """True when the client has closed the connection: nobody waits for the answer."""
        try:
            self._socket.settimeout(0)
            return not self._socket.recv(1, socket.MSG_PEEK)
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:
            return True


@dataclass(frozen=True, slots=True)
class Request:
    """A request that came to the right server and was put together correctly.

    ``path`` and ``query`` hold nothing but letters, digits and ``/ . _ -``; ``body`` is the JSON
    object of a POST.
    """

    method: str
    path: str
    query: Mapping[str, str]
    headers: Mapping[str, list[str]]
    body: Mapping[str, Any]

    def cookie(self, name: str) -> str | None:
        """The value of a cookie; None when it is missing or sent more than once."""
        pairs = [
            part.strip().partition("=")
            for h in self.headers.get("cookie", ())
            for part in h.split(";")
        ]
        values = [value for key, _, value in pairs if key == name]
        return values[0] if len(values) == 1 else None


def read_request(wire: Wire, authority: str) -> Request:
    """Read and check one request to the server at ``authority`` (``address:port``).

    Raises ``Refused`` for a request that gets an error as its answer, ``Dropped`` when there is
    nobody to answer.
    """
    head, rest = _read_head(wire)
    method, target, headers = parse_head(head)
    _check_origin(method, headers, authority)
    found = _TARGET.fullmatch(target)
    if method not in ("GET", "POST") or "transfer-encoding" in headers or found is None:
        raise Refused("bad_request")
    path, query = found[1], _parse_query(found[2] or "")
    if method == "GET":
        if headers.get("content-length", ["0"]) != ["0"]:
            raise Refused("bad_request")
        return Request(method, path, query, headers, {})
    length = _body_length(headers)
    while len(rest) < length:
        rest += wire.receive()
    return Request(method, path, query, headers, parse_body(rest[:length]))


def _read_head(wire: Wire) -> tuple[bytes, bytes]:
    """The request line and the headers, and what already came of the body."""
    data = bytearray()
    while True:
        data += wire.receive()
        if not 65 <= data[0] <= 90:
            raise Dropped  # not HTTP; a browser that tries https:// first gives up at once
        end = data.find(b"\r\n\r\n")
        if end > HEAD_BYTES or (end < 0 and len(data) > HEAD_BYTES):
            raise Refused("too_large")
        if end >= 0:
            return bytes(data[:end]), bytes(data[end + 4 :])


def parse_head(head: bytes) -> tuple[str, str, dict[str, list[str]]]:
    """Method, target and headers (by lower-case name, each with every value it was given)."""
    first, *lines = head.split(b"\r\n")
    request = _REQUEST_LINE.fullmatch(first)
    if request is None or len(lines) > MOST_HEADERS:
        raise Refused("bad_request")
    headers: dict[str, list[str]] = {}
    for line in lines:
        header = _HEADER.fullmatch(line)
        if header is None:
            raise Refused("bad_request")
        headers.setdefault(header[1].decode("ascii").lower(), []).append(
            header[2].decode("latin-1")
        )
    return request[1].decode("ascii"), request[2].decode("ascii"), headers


def _check_origin(method: str, headers: Mapping[str, list[str]], authority: str) -> None:
    """Refuse what was meant for another name (DNS rebinding) or comes from another page.

    A browser always sends ``Origin`` with a POST. With a GET it may leave it out, but one that
    is there must be ours.
    """
    origin = headers.get("origin", [])
    if headers.get("host") != [authority]:
        raise Refused("forbidden")
    if origin != [f"http://{authority}"] and (method != "GET" or origin):
        raise Refused("forbidden")


def _body_length(headers: Mapping[str, list[str]]) -> int:
    lengths, types = headers.get("content-length", []), headers.get("content-type", [])
    if len(types) != 1 or _JSON_TYPE.fullmatch(types[0]) is None:
        raise Refused("bad_request")
    if len(lengths) != 1 or re.fullmatch(r"[0-9]+", lengths[0]) is None:
        raise Refused("bad_request")
    if len(lengths[0]) > 9 or int(lengths[0]) > BODY_BYTES:
        raise Refused("too_large")
    return int(lengths[0])


def _parse_query(text: str) -> dict[str, str]:
    query: dict[str, str] = {}
    for part in text.split("&") if text else ():
        name, equals, value = part.partition("=")
        if not equals or not name or name in query:
            raise Refused("bad_request")
        query[name] = value
    return query


def parse_body(data: bytes) -> dict[str, Any]:
    """A JSON object. No name may come twice: which of the two counts would be a guess."""

    def once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        found = dict(pairs)
        if len(found) != len(pairs):
            raise ValueError("a name comes twice")
        return found

    try:
        body = json.loads(data.decode("utf-8"), object_pairs_hook=once)
    except (ValueError, RecursionError):
        raise Refused("bad_request") from None
    if not isinstance(body, dict):
        raise Refused("bad_request")
    return body
