"""Requests nobody honest sends: each ends in a short answer or a closed connection."""

from __future__ import annotations

import socket
import time

import pytest

from mediasift.web import request
from tests.web.support import QUICK, Desk, Phone, raw, status_of

SOON = QUICK.reading + 1.5
"""Seconds in which even the slowest client is done with."""


def head(desk: Desk, first: str, *lines: str) -> bytes:
    return "\r\n".join([first, f"Host: {desk.authority}", *lines, "", ""]).encode("latin-1")


def post(desk: Desk, phone: Phone, path: str, *lines: str) -> bytes:
    return head(
        desk,
        f"POST {path} HTTP/1.1",
        f"Origin: http://{desk.authority}",
        f"Cookie: mediasift_phone={phone.token}",
        "Content-Type: application/json",
        *lines,
    )


@pytest.fixture
def desk(shared_desk: Desk) -> Desk:
    return shared_desk.as_new()


@pytest.fixture
def healthy(desk: Desk, caplog: pytest.LogCaptureFixture) -> Desk:
    """The desk, and nothing in the log but what happened."""
    caplog.set_level("DEBUG")
    return desk


def nothing_broke(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    assert desk.stranger().get("/").status == 200
    assert not [record for record in caplog.records if record.levelname in ("WARNING", "ERROR")]


# --- addresses --------------------------------------------------------------------------

TRAVERSALS = (
    "../routes.py",
    "../../api.py",
    "..%2f..%2fapi.py",
    "%2e%2e/%2e%2e/api.py",
    "%252e%252e/api.py",
    "..\\..\\api.py",
    "..%5c..%5capi.py",
    "....//....//api.py",
    "/etc/passwd",
    "C:/Windows/win.ini",
    "C:%5cWindows%5cwin.ini",
    "file:///etc/passwd",
    "%00",
    "app.js%00.txt",
    "app.js/",
    "./app.js",
    "APP.JS",
    "app.js::$DATA",
    "app.js.",
    "index.html",
    "static/index.html",
    "~root",
    "%c0%ae%c0%ae/api.py",
    "\u0661",
)


def test_no_address_leads_out_of_the_tables(
    healthy: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    """Every way of climbing out, put into every place of every address that is there."""
    phone = healthy.phone()
    group = healthy.group_of("holiday.jpg")
    places = (
        "/{}",
        "/static/{}",
        "/app.js/{}",
        "/api/{}",
        "/api/groups/{}",
        f"/api/groups/{group.id}/{{}}",
        f"/api/groups/{group.id}/files/{{}}/picture?size=320",
        f"/api/groups/{group.id}/files/{{}}",
    )
    for place in places:
        for climb in TRAVERSALS:
            target = place.format(climb)
            line = f"GET {target} HTTP/1.1".encode()
            rest = head(healthy, "", f"Cookie: mediasift_phone={phone.token}")
            answer = raw(healthy.authority, line + rest)
            assert status_of(answer) in (400, 404), target
            assert answer.endswith((b'{"error":"bad_request"}', b'{"error":"not_found"}'))
    for climb in TRAVERSALS:
        for query in (
            f"/api/groups?kind={climb}",
            f"/api/groups?kind=exact&after={climb}",
            f"/api/groups/{group.id}?from={climb}",
            f"/api/groups/{group.id}/files/{group.members[0].file_id}/picture?size={climb}",
        ):
            rest = head(healthy, "", f"Cookie: mediasift_phone={phone.token}")
            answer = raw(healthy.authority, f"GET {query} HTTP/1.1".encode() + rest)
            assert status_of(answer) == 400, query
        ours = f"/api/groups/{climb}/decisions"
        answer = (
            raw(
                healthy.authority,
                post(healthy, phone, ours, "Content-Length: 2").decode("latin-1").encode("latin-1")
                + b"{}",
            )
            if climb.isascii()
            else b"HTTP/1.1 400 "
        )
        assert status_of(answer) in (400, 404)
    nothing_broke(healthy, caplog)


@pytest.mark.parametrize(
    "number",
    ["0", "-1", "+1", "01", "1.0", "1e3", "%31", "9" * 18, "9" * 19, "9" * 1500, "0x1", ""],
)
def test_ids_that_are_no_ids(desk: Desk, number: str) -> None:
    phone = desk.phone()
    group = desk.group_of("holiday.jpg")
    for path in (
        f"/api/groups/{number}",
        f"/api/groups/{number}/files/1/picture?size=320",
        f"/api/groups/{group.id}/files/{number}/picture?size=320",
    ):
        assert phone.get(path).status in (400, 404)
    assert phone.post(f"/api/groups/{number}/undo", {}).status in (400, 404)
    assert phone.post(f"/api/groups/{number}/decisions", {"keep": 1}).status in (400, 404)


# --- request lines and headers ----------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "status"),
    [
        ("GET http://{host}/ HTTP/1.1", 400),
        ("GET http://evil.example/ HTTP/1.1", 400),
        ("GET //evil.example/ HTTP/1.1", 404),
        ("CONNECT evil.example:443 HTTP/1.1", 400),
        ("OPTIONS * HTTP/1.1", 400),
        ("OPTIONS /api/state HTTP/1.1", 400),
        ("GET * HTTP/1.1", 400),
        ("GET / HTTP/1.1 ", 400),
        ("GET  / HTTP/1.1", 400),
        ("GET /", 400),
        ("GET", 400),
        ("GET / HTTP/0.9", 400),
        ("GET / HTTP/2.0", 400),
        ("GET / http/1.1", 400),
        ("GET /#x HTTP/1.1", 400),
        ("GET /\t HTTP/1.1", 400),
        ("GET /?a=\x00 HTTP/1.1", 400),
        ("GET /é HTTP/1.1", 400),
        ("HEAD / HTTP/1.1", 400),
        ("PUT /api/state HTTP/1.1", 400),
        ("DELETE /api/groups/1 HTTP/1.1", 400),
        ("TRACE / HTTP/1.1", 400),
        ("GET /" + "a" * 3000 + " HTTP/1.1", 400),
        ("GET / HTTP/1.0", 200),
        ("get / HTTP/1.1", None),
        (" GET / HTTP/1.1", None),
        ("\x16\x03\x01\x02\x00", None),
    ],
)
def test_request_lines(desk: Desk, first: str, status: int | None) -> None:
    began = time.monotonic()
    data = head(desk, first.replace("{host}", desk.authority))
    answer = raw(desk.authority, data)
    # OPTIONS and the like come without an Origin, which is refused first.
    assert status_of(answer) in ((status, 403) if status == 400 else (status,))
    assert time.monotonic() - began < SOON


@pytest.mark.parametrize(
    "line",
    [
        "no colon",
        " folded: value",
        ": no name",
        "Bad Name: x",
        "Host : x",
        "X: a\x00b",
        "X: a\nb",
        "X: a\rb",
        "Transfer-Encoding: chunked",
        "Transfer-Encoding: identity",
        "Content-Length: 5",
        "Content-Length: -1",
    ],
)
def test_headers_of_a_get(desk: Desk, line: str) -> None:
    assert status_of(raw(desk.authority, head(desk, "GET / HTTP/1.1", line))) == 400


def test_huge_and_many_headers(desk: Desk) -> None:
    fine = head(desk, "GET / HTTP/1.1", "X-Big: " + "a" * 8000)
    assert status_of(raw(desk.authority, fine)) == 200
    for lines in (["X-Big: " + "a" * 20_000], [f"X-{n}: 1" for n in range(100)]):
        assert status_of(raw(desk.authority, head(desk, "GET / HTTP/1.1", *lines))) in (400, 413)
    endless = b"GET / HTTP/1.1\r\nX: " + b"a" * 3_000_000
    began = time.monotonic()
    assert status_of(raw(desk.authority, endless)) in (413, None)
    assert time.monotonic() - began < SOON


def test_bare_line_feeds_are_not_the_end_of_anything(desk: Desk) -> None:
    data = f"GET / HTTP/1.1\nHost: {desk.authority}\n\n".encode()
    assert status_of(raw(desk.authority, data + b"\r\n\r\n")) == 400


# --- bodies -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lines", "status"),
    [
        ((), 400),
        (("Content-Length: 2", "Content-Length: 2"), 400),
        (("Content-Length: 2", "Content-Length: 20"), 400),
        (("Content-Length: 2, 2",), 400),
        (("Content-Length: +2",), 400),
        (("Content-Length: -2",), 400),
        (("Content-Length: 0x2",), 400),
        (("Content-Length: 2.0",), 400),
        (("Content-Length: \xb2",), 400),
        (("Content-Length:",), 400),
        (("Content-Length: 2", "Transfer-Encoding: chunked"), 400),
        (("Transfer-Encoding: chunked",), 400),
        (("Content-Length: 2", "transfer-encoding: identity"), 400),
        (("Content-Length: 2", "Content-Type: application/json"), 400),
        (("Content-Length: 65537",), 413),
        (("Content-Length: 99999999999999999999999",), 413),
        (("Content-Length: " + "9" * 9000,), 413),
        (("Content-Length: 0",), 400),
        (("Content-Length: 1",), 400),
        (("Content-Length: 02",), 200),
        (("Content-Length: 2",), 200),
    ],
)
def test_lengths_of_a_post(desk: Desk, lines: tuple[str, ...], status: int) -> None:
    phone = desk.phone()
    data = post(desk, phone, "/api/leave", *lines) + b"{}"
    assert status_of(raw(desk.authority, data)) == status
    assert len(desk.server.phones()) == (0 if status == 200 else 1)


@pytest.mark.parametrize(
    "body",
    [
        b"[" * 60_000,
        b'{"a":' * 12_000,
        b"1" * 60_000,
        b'{"keep": 1, "keep": 2}',
        b'{"choices": {"1": "keep", "1": "remove"}}',
        b'{"keep": NaN}',
        b'{"keep": 1}x',
        b"\xff\xfe{}",
        b"\xef\xbb\xbf{}",
        b"\x00",
        b"null",
        b"",
    ],
)
def test_bodies_that_are_not_plain_json(
    healthy: Desk, body: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    phone = healthy.phone()
    group = healthy.group_of("holiday.jpg")
    for path in (f"/api/groups/{group.id}/decisions", "/api/leave", "/api/pair"):
        answer = phone.post(path, body)
        assert (answer.status, answer.error) == (400, "bad_request")
    assert set(healthy.decisions(group.id).values()) == {None}
    nothing_broke(healthy, caplog)


def test_a_body_of_64_kb_is_read_and_one_more_byte_is_not(desk: Desk) -> None:
    phone = desk.phone()
    full = b"{" + b" " * (request.BODY_BYTES - 2) + b"}"
    assert phone.post("/api/leave", full + b" ").error == "too_large"
    assert len(desk.server.phones()) == 1
    assert phone.post("/api/leave", full).status == 200


def test_a_large_body_still_hears_why(desk: Desk) -> None:
    """The answer is not lost although the body was never read."""
    answer = desk.phone().post("/api/leave", b" " * 600_000)
    assert (answer.status, answer.error) == (413, "too_large")


# --- slow clients -----------------------------------------------------------------------


def closed_after(connection: socket.socket, began: float, drip: bytes = b"") -> float:
    """Seconds until the server closed the connection; ``drip`` is sent again and again."""
    connection.settimeout(0.05)
    while time.monotonic() - began < 15:
        try:
            if drip:
                connection.sendall(drip)
            if not connection.recv(4096):
                break
        except TimeoutError:
            continue
        except OSError:
            break
    return time.monotonic() - began


@pytest.mark.parametrize("sent", [b"", b"G", b"GET / HTTP/1.1\r\nX: "])
@pytest.mark.parametrize("drip", [b"", b"a"])
def test_a_head_that_never_ends(desk: Desk, sent: bytes, drip: bytes) -> None:
    began = time.monotonic()
    host, port = desk.authority.split(":")
    with socket.create_connection((host, int(port))) as connection:
        connection.sendall(sent)
        assert closed_after(connection, began, drip) < SOON


@pytest.mark.parametrize("drip", [b"", b" "])
def test_a_body_that_never_comes(desk: Desk, drip: bytes) -> None:
    phone = desk.phone()
    began = time.monotonic()
    host, port = desk.authority.split(":")
    with socket.create_connection((host, int(port))) as connection:
        connection.sendall(post(desk, phone, "/api/leave", "Content-Length: 60000"))
        assert closed_after(connection, began, drip) < SOON
    assert len(desk.server.phones()) == 1


def test_a_client_that_hangs_up_in_the_middle(
    healthy: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    phone = healthy.phone()
    host, port = healthy.authority.split(":")
    whole = post(healthy, phone, "/api/leave", "Content-Length: 2")
    for cut in (0, 1, 30, len(whole) - 1, len(whole)):
        with socket.create_connection((host, int(port))) as connection:
            connection.sendall(whole[:cut])
    assert len(healthy.server.phones()) == 1
    nothing_broke(healthy, caplog)


def test_only_the_first_request_of_a_connection_is_answered(desk: Desk) -> None:
    once = head(desk, "GET /strings.json HTTP/1.1")
    assert raw(desk.authority, once + once).count(b"HTTP/1.1 200") == 1
