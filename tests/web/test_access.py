"""Who gets in: pairing, cookies, Host and Origin, against the live server."""

from __future__ import annotations

import threading
from collections import Counter

import pytest

from mediasift.web import routes
from tests.web.support import IPHONE, Answer, Desk, Phone, raw, status_of

ADDRESSES = [(route.method, route.path.replace("{id}", "1")) for route in routes.ROUTES] + [
    ("GET", "/api/pair"),
    ("GET", "/api/nothing"),
    ("POST", "/api/nothing"),
    ("GET", "/api/"),
]


@pytest.fixture
def desk(shared_desk: Desk) -> Desk:
    return shared_desk.as_new()


def ask(phone: Phone, method: str, path: str) -> Answer:
    return phone.post(path, {}) if method == "POST" else phone.get(path)


def everything_is_refused(phone: Phone) -> None:
    token = phone.token
    for method, path in ADDRESSES:
        answer = ask(phone, method, path)
        assert (answer.status, answer.json) == (401, {"error": "not_paired"}), (method, path)
        assert phone.token == token


# --- pairing ----------------------------------------------------------------------------


def test_pairing_sets_a_cookie_that_scripts_and_other_sites_cannot_use(desk: Desk) -> None:
    phone = desk.stranger()
    shown = desk.server.new_code()
    assert shown.link == f"http://{desk.authority}/#{shown.text}" and shown.seconds == 300
    answer = phone.post("/api/pair", {"code": shown.text.replace("-", "").lower()})
    assert (answer.status, answer.json) == (200, {"ok": True})
    name, *rules = answer.headers["Set-Cookie"].split("; ")
    assert sorted(rules) == ["HttpOnly", "Path=/", "SameSite=Strict"]
    assert len(name.partition("=")[2]) == 64
    assert phone.get("/api/state").status == 200
    (known,) = desk.server.phones()
    assert (known.name, known.address) == ("iPhone", "127.0.0.1")
    assert desk.events == ["paired"] and desk.server.code() is None


def test_without_a_cookie_nothing_of_the_api_is_there(desk: Desk) -> None:
    everything_is_refused(desk.stranger())


@pytest.mark.parametrize("token", ["0" * 64, "x", "", "0" * 9000, "a b", '"'])
def test_with_a_wrong_cookie_nothing_of_the_api_is_there(desk: Desk, token: str) -> None:
    desk.phone()
    everything_is_refused(Phone(desk.authority, token=token))


def test_a_cookie_that_comes_twice_is_no_cookie(desk: Desk) -> None:
    phone = desk.phone()
    double = f"mediasift_phone={phone.token}; mediasift_phone={'0' * 64}"
    assert phone.get("/api/state", Cookie=double).error == "not_paired"
    beside = f"other=1; mediasift_phone={phone.token}; x"
    assert phone.get("/api/state", Cookie=beside).status == 200


def test_a_phone_that_was_disconnected_is_out(desk: Desk) -> None:
    phone, other = desk.phone(), desk.phone()
    first, _ = desk.server.phones()
    desk.server.disconnect(first.id)
    desk.server.disconnect("nobody")
    everything_is_refused(phone)
    assert other.get("/api/state").status == 200


def test_a_phone_is_out_after_twelve_hours(desk: Desk) -> None:
    phone = desk.phone()
    for _ in range(11):
        desk.clock.time += 3600
        assert phone.get("/api/state").status == 200
    desk.clock.time += 3600
    everything_is_refused(phone)


def test_a_phone_is_out_after_two_hours_without_use(desk: Desk) -> None:
    phone = desk.phone()
    desk.clock.time += 7199
    assert phone.get("/").status == 200  # the page itself is no use of the library
    assert desk.server.idle_seconds == 7199
    desk.clock.time += 1
    everything_is_refused(phone)


def test_a_phone_that_leaves_is_forgotten(desk: Desk) -> None:
    phone = desk.phone()
    token = phone.token
    assert phone.post("/api/leave", {}).json == {"ok": True}
    assert phone.token is None and desk.server.phones() == ()
    everything_is_refused(Phone(desk.authority, token=token))
    assert desk.events == ["paired", "left"]


def test_a_phone_that_pairs_again_is_one_phone(desk: Desk) -> None:
    phone = desk.phone()
    first = phone.token
    code = desk.server.new_code().text
    assert phone.post("/api/pair", {"code": code}).status == 200
    assert len(desk.server.phones()) == 1 and phone.token != first
    everything_is_refused(Phone(desk.authority, token=first))


def test_a_code_that_is_too_old_or_used(desk: Desk) -> None:
    phone = desk.stranger()
    assert phone.post("/api/pair", {"code": "K7MP-4XQ2"}).error == "code_void"
    old = desk.server.new_code().text
    desk.clock.time += 300
    assert phone.post("/api/pair", {"code": old}).error == "code_void"
    used = desk.server.new_code().text
    assert phone.post("/api/pair", {"code": used}).status == 200
    again = desk.stranger().post("/api/pair", {"code": used})
    assert (again.status, again.error) == (403, "code_void")
    assert len(desk.server.phones()) == 1 and "code_void" not in desk.events


def test_five_wrong_codes(desk: Desk) -> None:
    phone, code = desk.stranger(), desk.server.new_code().text
    answers = [phone.post("/api/pair", {"code": "2222-2222"}) for _ in range(5)]
    assert [a.status for a in answers] == [403] * 5
    assert [a.error for a in answers] == ["wrong_code"] * 4 + ["code_void"]
    assert desk.server.code() is None and desk.events == ["code_void"]
    assert phone.post("/api/pair", {"code": code}).error == "code_void"
    second = desk.server.new_code().text
    for _ in range(4):
        assert phone.post("/api/pair", {"code": "2222-2222"}).error == "wrong_code"
    assert phone.post("/api/pair", {"code": second}).status == 200
    limited = desk.stranger()
    third = desk.server.new_code().text
    answer = limited.post("/api/pair", {"code": third})
    assert (answer.status, answer.error) == (429, "too_many")
    desk.clock.time += 60
    assert limited.post("/api/pair", {"code": third}).status == 200


def test_five_wrong_codes_from_twenty_threads_at_once(desk: Desk) -> None:
    code = desk.server.new_code().text
    gate, lock = threading.Barrier(20), threading.Lock()
    answers: Counter[str] = Counter()
    # More connections at once than one address may have, so each thread asks until it is heard.

    def run() -> None:
        gate.wait()
        while True:
            try:
                error = desk.stranger().post("/api/pair", {"code": "2222-2222"}).error
                break
            except OSError:
                continue
        with lock:
            answers[error] += 1

    threads = [threading.Thread(target=run) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert answers == {"wrong_code": 4, "code_void": 16}
    assert desk.events == ["code_void"]
    assert desk.stranger().post("/api/pair", {"code": code}).error == "code_void"


@pytest.mark.parametrize(
    "body", [{}, {"code": 5}, {"code": None}, {"code": ["K"]}, {"code": "K", "x": 1}, [], "K", 1]
)
def test_a_body_that_is_not_a_code_is_no_try(desk: Desk, body: object) -> None:
    desk.server.new_code()
    for _ in range(6):
        answer = desk.stranger().post("/api/pair", body)
        assert (answer.status, answer.error) == (400, "bad_request")
    assert desk.server.code() is not None


# --- where a request comes from ---------------------------------------------------------


def other_hosts(desk: Desk) -> list[str]:
    port = desk.port
    return [
        f"localhost:{port}",
        "127.0.0.1",
        f"127.0.0.1:{port + 1}",
        f"127.0.0.1:0{port}",
        f"127.0.0.2:{port}",
        f"evil.example:{port}",
        f"127.0.0.1:{port}.evil.example",
        f"evil@127.0.0.1:{port}",
        f"127.0.0.1:{port}, evil.example",
        "",
    ]


def test_another_host_is_refused(desk: Desk) -> None:
    phone, code = desk.phone(), desk.server.new_code().text
    for host in other_hosts(desk):
        for answer in (
            phone.get("/", Host=host),
            phone.get("/api/state", Host=host),
            phone.get("/nothing", Host=host),
            phone.post("/api/leave", {}, Host=host),
            phone.post("/api/pair", {"code": code}, Host=host),
        ):
            assert (answer.status, answer.error) == (403, "forbidden"), host
    assert desk.server.code() is not None and len(desk.server.phones()) == 1


def head(desk: Desk, phone: Phone, method: str, path: str, *lines: str) -> bytes:
    text = [f"{method} {path} HTTP/1.1", *lines, f"Cookie: mediasift_phone={phone.token}", "", ""]
    return "\r\n".join(text).encode()


def test_two_host_headers_are_refused(desk: Desk) -> None:
    phone = desk.phone()
    good, bad = f"Host: {desk.authority}", "Host: evil.example"
    body = (
        "Content-Type: application/json",
        "Content-Length: 2",
        f"Origin: http://{desk.authority}",
    )
    for hosts in ((good, bad), (bad, good), (good, good), ()):
        assert status_of(raw(desk.authority, head(desk, phone, "GET", "/", *hosts))) == 403
        post = head(desk, phone, "POST", "/api/leave", *hosts, *body) + b"{}"
        assert status_of(raw(desk.authority, post)) == 403
    assert status_of(raw(desk.authority, head(desk, phone, "GET", "/api/state", good))) == 200
    assert len(desk.server.phones()) == 1


def test_another_origin_is_refused(desk: Desk) -> None:
    phone, code = desk.phone(), desk.server.new_code().text
    port = desk.port
    for origin in (
        "null",
        "http://evil.example",
        f"http://localhost:{port}",
        "http://127.0.0.1",
        f"http://127.0.0.1:{port + 1}",
        f"https://127.0.0.1:{port}",
        f"http://127.0.0.1:{port}/",
        f"HTTP://127.0.0.1:{port}",
        f"http://127.0.0.1:{port}.evil.example",
        "",
    ):
        for answer in (
            phone.get("/", Origin=origin),
            phone.get("/api/state", Origin=origin),
            phone.post("/api/leave", {}, Origin=origin),
            phone.post("/api/pair", {"code": code}, Origin=origin),
        ):
            assert (answer.status, answer.error) == (403, "forbidden"), origin
    # A GET may come without an Origin, a POST never does.
    assert phone.get("/api/state", Origin=f"http://{desk.authority}").status == 200
    assert phone.post("/api/leave", {}, Origin=None).error == "forbidden"
    assert phone.post("/api/pair", {"code": code}, Origin=None).error == "forbidden"
    assert desk.server.code() is not None and len(desk.server.phones()) == 1


def test_two_origins_are_refused(desk: Desk) -> None:
    phone = desk.phone()
    ours, host = f"Origin: http://{desk.authority}", f"Host: {desk.authority}"
    body = ("Content-Type: application/json", "Content-Length: 2")
    for origins in ((ours, "Origin: http://evil.example"), (ours, ours)):
        post = head(desk, phone, "POST", "/api/leave", host, *origins, *body) + b"{}"
        assert status_of(raw(desk.authority, post)) == 403
        get = head(desk, phone, "GET", "/api/state", host, *origins)
        assert status_of(raw(desk.authority, get)) == 403
    assert len(desk.server.phones()) == 1


@pytest.mark.parametrize(
    "kind",
    [
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=x",
        "text/plain",
        "text/plain; application/json",
        "application/json; charset=utf-16",
        "application/jsonp",
        "",
        None,
    ],
)
def test_a_form_of_another_site_is_refused(desk: Desk, kind: str | None) -> None:
    """A page elsewhere can send a form with JSON in it: both its Origin and its type betray it."""
    phone, code = desk.phone(), desk.server.new_code().text
    evil = "http://evil.example"
    for path, body in (("/api/leave", {}), ("/api/pair", {"code": code})):
        crossed = phone.post(path, body, Origin=evil, Content_Type=kind)
        assert (crossed.status, crossed.error) == (403, "forbidden")
        answer = phone.post(path, body, Content_Type=kind)
        assert (answer.status, answer.error) == (400, "bad_request")
    assert desk.server.code() is not None and len(desk.server.phones()) == 1


def test_the_type_may_name_its_letters(desk: Desk) -> None:
    phone = desk.phone()
    answer = phone.post("/api/leave", {}, Content_Type="Application/JSON; charset=UTF-8")
    assert answer.status == 200


# --- what every answer says -------------------------------------------------------------


def test_every_answer_carries_the_rules_and_names_no_software(desk: Desk) -> None:
    phone = desk.phone()
    group = desk.group_of("holiday.jpg")
    file_id = group.members[0].file_id
    answers = [
        *(phone.get(path) for path in routes.PAGE),
        phone.get("/api/state"),
        phone.get(f"/api/groups/{group.id}/files/{file_id}/picture?size=320"),
        phone.get("/nothing"),
        phone.get("/api/groups?kind=nothing"),
        phone.get("/", Host="evil.example"),
        phone.ask("PUT", "/", None, {}),
        desk.stranger().get("/api/state"),
        phone.post("/api/leave", {}),
    ]
    policy = (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    expected = {
        "Content-Security-Policy": policy,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Cache-Control": "no-store",
        "Connection": "close",
    }
    for answer in answers:
        assert expected.items() <= answer.headers.items()
        others = answer.headers.keys() - expected.keys()
        assert others <= {"Content-Type", "Content-Length", "Set-Cookie"}
        assert "python" not in str(answer.headers).lower()


def test_the_page_is_there_for_everybody_in_the_language_of_the_pc(desk: Desk) -> None:
    stranger = desk.stranger()
    kinds = {path: stranger.get(path).headers["Content-Type"] for path in routes.PAGE}
    assert kinds == {
        "/": "text/html; charset=utf-8",
        "/app.js": "text/javascript; charset=utf-8",
        "/logic.js": "text/javascript; charset=utf-8",
        "/app.css": "text/css; charset=utf-8",
        "/strings.json": "application/json; charset=utf-8",
        "/icon.svg": "image/svg+xml",
    }
    assert b'<html lang="en" dir="ltr">' in stranger.get("/").body
    desk.server.set_language("ar")
    assert b'<html lang="ar" dir="rtl">' in stranger.get("/").body
    desk.server.set_language('ar"><script>')
    assert b'<html lang="en" dir="ltr">' in stranger.get("/").body


def test_a_phone_has_a_name_from_its_browser(desk: Desk) -> None:
    desk.phone(IPHONE)
    desk.phone("<b>")
    assert [phone.name for phone in desk.server.phones()] == ["iPhone", "b"]
