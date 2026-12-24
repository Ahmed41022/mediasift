"""The switch: listening, limits, stopping, and what is left afterwards."""

from __future__ import annotations

import contextlib
import socket
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import Future
from pathlib import Path
from typing import Any

import pytest

from mediasift.api import MediaSiftError
from mediasift.web import PhoneServer, PhoneServerError, server, views
from mediasift.web.server import Limits, is_local
from tests.web.support import Desk, Phone, QuickServer


def never(_work: Any) -> Future[Any]:
    raise AssertionError("nothing is written here")


def web_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith("mediasift-phone")]


@contextlib.contextmanager
def connected(desk: Desk, count: int) -> Iterator[list[socket.socket]]:
    """Connections that send nothing."""
    host, port = desk.authority.split(":")
    open_now: list[socket.socket] = []
    try:
        for _ in range(count):
            open_now.append(socket.create_connection((host, int(port)), timeout=10))
        yield open_now
    finally:
        for connection in open_now:
            connection.close()


def patient(desk: Desk) -> None:
    """Start again with limits so long that only ``stop`` can be what ends a wait."""
    long = Limits(reading=30, sending=30, library=30, saving=30, picture=30, stopping=20)
    desk.server.stop()
    desk.server.limits = long
    desk.server.start()


@pytest.mark.parametrize(
    ("address", "local"),
    [
        ("127.0.0.1", True),
        ("10.1.2.3", True),
        ("172.16.0.1", True),
        ("172.31.255.254", True),
        ("192.168.137.1", True),
        ("169.254.9.9", True),
        ("172.32.0.1", False),
        ("192.169.0.1", False),
        ("100.64.0.1", False),
        ("8.8.8.8", False),
        ("0.0.0.0", False),
        ("255.255.255.255", False),
        ("224.0.0.1", False),
        ("::", False),
        ("::1", False),
        ("::ffff:127.0.0.1", False),
        ("localhost", False),
        ("127.1", False),
        ("127.0.0.01", False),
        (" 127.0.0.1", False),
        ("", False),
    ],
)
def test_private_addresses(address: str, local: bool) -> None:
    assert is_local(address) is local


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "", "localhost", "8.8.8.8", "example.org"])
def test_only_a_private_address_is_listened_on(
    desk: Desk, host: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def listen(*_: Any) -> None:
        raise AssertionError("it tried to listen")

    monkeypatch.setattr(server, "_listen", listen)
    other = PhoneServer(desk.lib, never, host=host, port=0)
    with pytest.raises(PhoneServerError):
        other.start()
    assert not other.running and other.url == "" and issubclass(PhoneServerError, MediaSiftError)


def test_clients_from_elsewhere_are_not_answered(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone = desk.phone()
    monkeypatch.setattr(server, "is_local", lambda address: address != "127.0.0.1")
    with pytest.raises(OSError):
        phone.get("/")
    monkeypatch.undo()
    assert phone.get("/api/state").status == 200


def test_a_port_that_is_taken_is_left_alone(desk: Desk) -> None:
    other = QuickServer(desk.lib, never, host="127.0.0.1", port=desk.port)
    other.start()
    try:
        assert other.url != desk.server.url
        assert Phone(other.url[7:-1]).get("/").status == 200
        assert desk.stranger().get("/").status == 200
    finally:
        other.stop()


@pytest.mark.skipif(sys.platform != "win32", reason="Linux never shares a port that is in use")
def test_no_program_can_take_the_port_over(desk: Desk) -> None:
    run = desk.server._run
    assert run is not None and sys.platform == "win32"
    assert run._listener.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE)
    with socket.socket() as thief:
        thief.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            thief.bind(("127.0.0.1", desk.port))


def test_a_library_that_cannot_be_read_is_an_error(tmp_path: Path) -> None:
    other = QuickServer(tmp_path / "nothing", never, host="127.0.0.1", port=0)
    with pytest.raises(PhoneServerError):
        other.start()
    assert not other.running and web_threads() == []


def test_while_it_is_off(tmp_path: Path) -> None:
    off = PhoneServer(tmp_path, never, host="127.0.0.1", port=0)
    assert (off.running, off.url, off.code(), off.phones(), off.idle_seconds) == (
        *(False, "", None, ()),
        0.0,
    )
    off.disconnect("x")
    off.stop()
    with pytest.raises(PhoneServerError):
        off.new_code()


def test_stopping_forgets_everything_and_leaves_no_thread(desk: Desk) -> None:
    phone = desk.phone()
    code = desk.server.new_code().text
    port = desk.port
    desk.server.start()  # it is on already
    assert desk.port == port and desk.server.running and len(web_threads()) >= 2
    run = desk.server._run
    assert run is not None and len(run.pairing.phones()) == 1
    desk.server.stop()
    assert run.pairing.phones() == () and run.pairing.code() is None
    desk.server.stop()
    assert not desk.server.running and web_threads() == []
    with pytest.raises(OSError):
        phone.get("/")
    desk.server.start()
    phone.authority = desk.authority
    assert phone.get("/api/state").error == "not_paired"
    assert phone.post("/api/pair", {"code": code}).error == "code_void"
    assert desk.server.phones() == () and desk.phone().get("/api/state").status == 200


def test_stopping_does_not_wait_for_clients(desk: Desk) -> None:
    patient(desk)
    with connected(desk, 10) as clients:
        for client in clients[:5]:
            client.sendall(b"GET / HTTP/1.1\r\nHost")
        time.sleep(0.2)
        began = time.monotonic()
        desk.server.stop()
        assert time.monotonic() - began < 1.0
        assert web_threads() == []


def test_stopping_while_an_answer_is_not_taken(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A client that asks for a lot and reads nothing keeps its thread waiting."""
    patient(desk)
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    monkeypatch.setattr(views, "display_path", lambda _: "x" * 1_000_000)
    with connected(desk, 1) as (client,):
        ask = f"GET /api/groups/{group.id} HTTP/1.1\r\nHost: {desk.authority}\r\n"
        client.sendall(f"{ask}Cookie: mediasift_phone={phone.token}\r\n\r\n".encode())
        time.sleep(0.5)
        # Windows takes any amount from a program at once, so there nothing has to wait.
        assert sys.platform == "win32" or "mediasift-phone" in web_threads()
        began = time.monotonic()
        desk.server.stop()
        assert time.monotonic() - began < 1.0 and web_threads() == []


def test_stopping_while_the_pc_is_busy(desk: Desk) -> None:
    """The decision that waited is not saved later either."""
    patient(desk)
    phone, group = desk.phone(), desk.group_of("holiday.jpg")

    def decide() -> None:
        with contextlib.suppress(OSError):
            phone.post(f"/api/groups/{group.id}/decisions", {"keep": group.members[0].file_id})

    thread = threading.Thread(target=decide)
    with desk.pc.occupied():
        thread.start()
        time.sleep(0.2)
        began = time.monotonic()
        desk.server.stop()
        assert time.monotonic() - began < 1.0 and web_threads() == []
    thread.join()
    assert set(desk.decisions(group.id).values()) == {None}


def test_one_address_cannot_take_every_connection(desk: Desk) -> None:
    each = desk.server.limits.connections_each
    with connected(desk, each) as held:
        time.sleep(0.2)
        with pytest.raises(OSError):
            desk.stranger().get("/")
        held.pop().close()
        time.sleep(0.2)
        assert desk.stranger().get("/").status == 200


def test_events_that_fail_do_not_fail_the_phone(desk: Desk) -> None:
    def broken(_event: str) -> None:
        raise RuntimeError("the window is gone")

    desk.server._on_event = broken
    assert desk.phone().get("/api/state").status == 200


def test_the_server_can_be_stopped_from_an_event(desk: Desk) -> None:
    def stop(_event: str) -> None:
        desk.server.stop()

    desk.server._on_event = stop
    phone, code = desk.stranger(), desk.server.new_code().text
    with contextlib.suppress(OSError):
        phone.post("/api/pair", {"code": code})
    ends = time.monotonic() + 5
    while web_threads() and time.monotonic() < ends:
        time.sleep(0.02)
    assert web_threads() == [] and not desk.server.running
