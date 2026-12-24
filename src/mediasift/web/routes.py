"""Everything the phone page can ask for. What is not in ``PAGE`` or ``ROUTES`` does not exist.

``tests/web/test_routes.py`` holds a second copy of both lists and fails when they differ, so
nothing gets in here by accident.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from mediasift.api import CHOICES, KINDS, GroupInfo, Library, LibraryBusy, LibraryError, PageCursor
from mediasift.web.auth import CodeVoided, Pairing, Session, phone_name
from mediasift.web.decisions import Wish, decide, find_group, still_welcome, undo
from mediasift.web.errors import Refused
from mediasift.web.pictures import SIDES, Pictures
from mediasift.web.request import Request
from mediasift.web.views import Note, Reason, group_view, root_paths, state_view
from mediasift.web.waiting import LibraryReader, LibraryWriter

log = logging.getLogger(__name__)

COOKIE = "mediasift_phone"
_COOKIE_RULES = "HttpOnly; SameSite=Strict; Path=/"

GROUPS_PER_PAGE = 10
MEMBERS_IN_LIST = 9
MEMBERS_PER_PAGE = 60

_JSON = "application/json; charset=utf-8"
_ID = r"([1-9][0-9]{0,17})"  # always fits SQLite's 64 bits
_WHOLE_ID = re.compile(_ID)
_COUNT = re.compile(r"[0-9]{1,9}")
_CURSOR = re.compile(r"([0-9]{1,18})-" + _ID)
_SECONDS = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,20})?")
_TOKEN = re.compile(r"[0-9a-f]{64}")

PAGE = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/logic.js": ("logic.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/strings.json": ("strings.json", _JSON),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}
"""The files anybody may get, by address. They hold nothing of the library."""

_RIGHT_TO_LEFT = frozenset({"ar", "fa", "he", "ur"})
_HTML_TAG = re.compile(rb"<html\b[^>]*>", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Answer:
    """What is sent back. ``cookie`` is a whole ``Set-Cookie`` value."""

    status: int
    type: str
    body: bytes
    cookie: str | None = None


def json_answer(value: Mapping[str, Any], status: int = 200, cookie: str | None = None) -> Answer:
    text = json.dumps(value, allow_nan=False, separators=(",", ":"))
    return Answer(status, _JSON, text.encode("ascii"), cookie)


def error_answer(refused: Refused) -> Answer:
    return json_answer({"error": refused.code}, refused.status)


@dataclass(frozen=True, slots=True)
class Call:
    """One request of a paired phone: who asks, for which ids, and whether it still waits."""

    request: Request
    session: Session
    ids: tuple[int, ...]
    gone: Callable[[], bool]

    def query(self, *known: str) -> Mapping[str, str]:
        """The parameters. One that is not ``known`` is refused."""
        if not self.request.query.keys() <= set(known):
            raise Refused("bad_request")
        return self.request.query

    def body(self, *known: str) -> Mapping[str, Any]:
        """The body, which has exactly one of the names ``known``, or none when there are none."""
        body = self.request.body
        if len(body) != min(1, len(known)) or not body.keys() <= set(known):
            raise Refused("bad_request")
        return body


Handler = Callable[["PhoneApi", Call], Answer]


@dataclass(frozen=True, slots=True)
class Route:
    """An address of the API for paired phones. ``{id}`` stands for a number."""

    method: str
    path: str
    handler: Handler = field(repr=False)

    def ids(self, method: str, path: str) -> tuple[int, ...] | None:
        """The numbers in ``path``, or None when the request is not for this route."""
        pattern = re.escape(self.path).replace(re.escape("{id}"), _ID)
        found = re.fullmatch(pattern, path) if method == self.method else None
        return None if found is None else tuple(int(number) for number in found.groups())


@dataclass(slots=True)
class PhoneApi:
    """Answers requests. Knows no sockets; any thread may call ``answer``."""

    pairing: Pairing
    reader: LibraryReader
    writer: LibraryWriter
    pictures: Pictures
    files: Mapping[str, bytes]
    reason: Reason
    note: Note
    tell: Callable[[str], None]
    language: Callable[[], str]

    def answer(self, request: Request, address: str, gone: Callable[[], bool]) -> Answer:
        """The answer to a request, or ``Refused``.

        An address of the API tells a phone that is not paired nothing, not even whether it
        exists.
        """
        if request.path in PAGE and request.method == "GET":
            return self._page(request.path)
        if not request.path.startswith("/api/"):
            raise Refused("not_found")
        token = request.cookie(COOKIE)
        known = token is not None and _TOKEN.fullmatch(token) is not None
        session = self.pairing.session(token, address) if known and token is not None else None
        if (request.method, request.path) == PAIR:
            return self._pair(request, address, session)
        if session is None:
            raise Refused("not_paired")
        for route in ROUTES:
            ids = route.ids(request.method, request.path)
            if ids is not None:
                return route.handler(self, Call(request, session, ids, gone))
        raise Refused("not_found")

    def _page(self, path: str) -> Answer:
        name, kind = PAGE[path]
        body = self.files[name]
        if path == "/":
            body = in_language(body, self.language())
        return Answer(200, kind, body)

    # --- pairing ---

    def _pair(self, request: Request, address: str, earlier: Session | None) -> Answer:
        code = request.body.get("code")
        if len(request.body) != 1 or not isinstance(code, str):
            raise Refused("bad_request")
        name = phone_name(" ".join(request.headers.get("user-agent", ())))
        try:
            token, _ = self.pairing.pair(code, name=name, address=address)
        except CodeVoided:
            log.info("a pairing code is void after too many wrong tries")
            self.tell("code_void")
            raise
        if earlier is not None:  # the browser forgets its earlier token, so the server does too
            self.pairing.forget(earlier.phone.id)
        log.info("a phone was paired")
        self.tell("paired")
        return json_answer({"ok": True}, cookie=f"{COOKIE}={token}; {_COOKIE_RULES}")

    def leave(self, call: Call) -> Answer:
        call.body()
        self.pairing.forget(call.session.phone.id)
        log.info("a phone has left")
        self.tell("left")
        return json_answer({"ok": True}, cookie=f"{COOKIE}=; Max-Age=0; {_COOKIE_RULES}")

    # --- looking ---

    def state(self, call: Call) -> Answer:
        call.query()
        return json_answer(self.reader.ask(state_view))

    def groups(self, call: Call) -> Answer:
        query = call.query("kind", "after")
        kind = query.get("kind")
        if kind not in KINDS:
            raise Refused("bad_request")
        after = _cursor(query["after"]) if "after" in query else None

        def read(library: Library) -> dict[str, Any]:
            page = library.list_groups(kind, limit=GROUPS_PER_PAGE, after=after)
            roots = root_paths(library)
            nxt = page.next
            return {
                "groups": [
                    group_view(
                        group,
                        roots,
                        self.reason,
                        self.note,
                        count=MEMBERS_IN_LIST,
                        undo=group.id in call.session.history,
                    )
                    for group in page.groups
                ],
                "next": None if nxt is None else f"{nxt.reclaimable_bytes}-{nxt.group_id}",
            }

        return json_answer(self.reader.ask(read))

    def group(self, call: Call) -> Answer:
        start = call.query("from").get("from", "0")
        if _COUNT.fullmatch(start) is None:
            raise Refused("bad_request")
        return self._group_answer(
            call, self.reader.ask(partial(_with_roots, call.ids[0])), int(start)
        )

    def _group_answer(
        self, call: Call, found: tuple[GroupInfo, dict[int, Path]], first: int = 0
    ) -> Answer:
        group, roots = found
        return json_answer(
            group_view(
                group,
                roots,
                self.reason,
                self.note,
                first=first,
                count=MEMBERS_PER_PAGE,
                undo=group.id in call.session.history,
            )
        )

    def picture(self, call: Call) -> Answer:
        query = call.query("size", "at")
        group_id, file_id = call.ids
        size, at = query.get("size"), query.get("at")
        if size not in {str(side) for side in SIDES}:
            raise Refused("bad_request")
        if at is not None and _SECONDS.fullmatch(at) is None:
            raise Refused("bad_request")

        def read(library: Library) -> Any:
            try:
                return library.group_member(group_id, file_id)
            except LibraryBusy:
                raise
            except LibraryError:
                raise Refused("not_found") from None

        member = self.reader.ask(read)
        seconds = None if at is None else float(at)
        return Answer(200, "image/jpeg", self.pictures.jpeg(member, int(size), seconds, call.gone))

    # --- deciding ---

    def decisions(self, call: Call) -> Answer:
        wish = _wish(call.body("choices", "keep"))
        history = call.session.history
        return self._save(call, lambda library: decide(library, call.ids[0], wish, history))

    def undo(self, call: Call) -> Answer:
        call.body()
        history = call.session.history
        if call.ids[0] not in history:
            raise Refused("not_found")  # no need to ask the busy PC
        return self._save(call, lambda library: undo(library, call.ids[0], history))

    def _save(self, call: Call, change: Callable[[Library], GroupInfo]) -> Answer:
        def work(library: Library) -> tuple[GroupInfo, dict[int, Path]]:
            still_welcome(partial(self.pairing.is_paired, call.session))
            return change(library), root_paths(library)

        found = self.writer.run(work)
        self.tell("decided")
        return self._group_answer(call, found)


PAIR = ("POST", "/api/pair")
"""The one address of the API that is there without a pairing."""

ROUTES = (
    Route("POST", "/api/leave", PhoneApi.leave),
    Route("GET", "/api/state", PhoneApi.state),
    Route("GET", "/api/groups", PhoneApi.groups),
    Route("GET", "/api/groups/{id}", PhoneApi.group),
    Route("POST", "/api/groups/{id}/decisions", PhoneApi.decisions),
    Route("POST", "/api/groups/{id}/undo", PhoneApi.undo),
    Route("GET", "/api/groups/{id}/files/{id}/picture", PhoneApi.picture),
)
"""What a paired phone may ask for."""


def in_language(page: bytes, language: str) -> bytes:
    """The page with its language and direction in the ``<html>`` tag."""
    direction = "rtl" if language.split("-")[0] in _RIGHT_TO_LEFT else "ltr"
    tag = f'<html lang="{language}" dir="{direction}">'.encode("ascii")
    return _HTML_TAG.sub(lambda _: tag, page, count=1)


def _with_roots(group_id: int, library: Library) -> tuple[GroupInfo, dict[int, Path]]:
    return find_group(library, group_id), root_paths(library)


def _cursor(text: str) -> PageCursor:
    found = _CURSOR.fullmatch(text)
    if found is None:
        raise Refused("bad_request")
    return PageCursor(int(found[1]), int(found[2]))


def _wish(body: Mapping[str, Any]) -> Wish:
    """What the body of a decision asks for. Every part must have the right type and form."""
    if "keep" in body:
        file_id = body["keep"]
        if type(file_id) is not int or _WHOLE_ID.fullmatch(str(file_id)) is None:
            raise Refused("bad_request")
        return Wish({}, file_id)
    choices = body["choices"]
    if not isinstance(choices, dict) or not choices:
        raise Refused("bad_request")
    for key, choice in choices.items():
        if _WHOLE_ID.fullmatch(key) is None or choice not in CHOICES:
            raise Refused("bad_request")
    return Wish({int(key): choice for key, choice in choices.items()})
