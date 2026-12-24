"""What the tests of the phone page share: a library, a PC thread, phones, and raw sockets."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import queue
import shutil
import socket
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mediasift import api
from mediasift.api import GroupInfo, Library
from mediasift.web import PhoneServer
from mediasift.web.server import Limits
from tests.media.audio import add_silence, encode, melody, with_cover, write_wav
from tests.media.images import build_exif, flat_image, save_jpeg, scene
from tests.media.video import reencode, scene_video

COOKIE = "mediasift_phone"
PLACE = (30.0444, 31.2357)
CAMERA = "Acme Snap"
PAIRS = 12
MANY = 70

IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)

QUICK = Limits(
    reading=1.2, sending=3.0, library=10.0, saving=0.6, picture=10.0, connections_each=16
)


class QuickServer(PhoneServer):
    """The server with less patience, so that tests of slow clients are quick."""

    limits = QUICK


class Clock:
    """A clock that only moves when it is told to."""

    def __init__(self) -> None:
        self.time = 1000.0

    def __call__(self) -> float:
        return self.time


# --- media ------------------------------------------------------------------------------


def build_photos(root: Path) -> Path:
    """Identical pictures in groups of every size the page treats differently."""
    exif = build_exif(make=CAMERA, model="5", gps=PLACE, orientation=6)
    first = save_jpeg(scene(7, (900, 600)), root / "Camera" / "holiday.jpg", exif=exif)
    for name in ("Copies/holiday (1).jpg", "رحلة/عطلة.jpg"):
        _copy(first, root / name)
    save_jpeg(scene(7, (450, 300)).rotate(-90, expand=True), root / "Sent" / "small.jpg")
    broken = root / "Camera" / "broken.jpg"
    broken.write_bytes(b"\xff\xd8\xff\xe0" + b"not a picture " * 400)
    _copy(broken, root / "Copies" / "broken.jpg")
    for number in range(PAIRS):
        colour = (10 * number, 200 - 10 * number, 90)
        made = save_jpeg(
            flat_image(colour, (40 + number, 30)), root / "Pairs" / f"pair {number}.jpg"
        )
        _copy(made, root / "Pairs again" / f"pair {number}.jpg")
    many = save_jpeg(flat_image((9, 9, 200), (30, 30)), root / "Many" / "0.jpg")
    for number in range(1, MANY):
        _copy(many, root / "Many" / f"{number}.jpg")
    return root


def copy_photos(photos: Path, root: Path) -> None:
    """A copy for one test, with a second name for one of the files (a copy would lose it)."""
    shutil.copytree(photos, root)
    os.link(root / "Camera" / "holiday.jpg", root / "Camera" / "linked.jpg")


def find_photos(library: Library) -> None:
    library.find_exact()
    library.find_similar()


def build_films(root: Path, work: Path) -> Path:
    """Two copies of a video, and a song with a cover beside one without."""
    film = scene_video(root / "Clips" / "film.mp4", 3, duration=4.0, audio=True)
    reencode(film, root / "Sent" / "film small.mp4")
    root.joinpath("Music").mkdir()
    sound = melody(5, duration=6.0)
    song = encode(write_wav(work / "a.wav", sound), work / "plain.mp3", "128k")
    cover = save_jpeg(scene(5, (300, 300)), work / "cover.jpg")
    with_cover(song, cover, root / "Music" / "covered.mp3")
    late = write_wav(work / "b.wav", add_silence(sound, 0.3, 0.0))
    encode(late, root / "Music" / "bare.mp3", "64k")
    return root


def find_films(library: Library) -> None:
    library.find_videos()
    library.find_audio()


def _copy(source: Path, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source.read_bytes())
    return target


# --- the PC -----------------------------------------------------------------------------


class LibraryThread:
    """Owns the writing library, as the window's worker does."""

    def __init__(self, directory: Path) -> None:
        self._queue: queue.Queue[tuple[Future[Any], Callable[[Library], Any]] | None] = (
            queue.Queue()
        )
        self._directory = directory
        self.ran = 0
        self._thread = threading.Thread(target=self._loop, name="test-library")
        self._thread.start()

    def write(self, work: Callable[[Library], Any]) -> Future[Any]:
        future: Future[Any] = Future()
        self._queue.put((future, work))
        return future

    def call(self, work: Callable[[Library], Any]) -> Any:
        return self.write(work).result(120)

    @contextlib.contextmanager
    def occupied(self) -> Iterator[None]:
        """A long job is running meanwhile."""
        begun, end = threading.Event(), threading.Event()

        def job(_library: Library) -> None:
            begun.set()
            end.wait(60)

        future = self.write(job)
        assert begun.wait(10)
        try:
            yield
        finally:
            end.set()
            future.result(10)

    def close(self) -> None:
        self._queue.put(None)
        self._thread.join(30)
        assert not self._thread.is_alive()

    def _loop(self) -> None:
        with Library.open(self._directory) as library:
            while (task := self._queue.get()) is not None:
                future, work = task
                if not future.set_running_or_notify_cancel():
                    continue
                self.ran += 1
                try:
                    result = work(library)
                except BaseException as exc:  # noqa: BLE001 - as the worker does
                    future.set_exception(exc)
                else:
                    future.set_result(result)


@dataclass
class Desk:
    """The PC: its server, its library thread, its clock and what the server told it."""

    server: PhoneServer
    pc: LibraryThread
    clock: Clock
    events: list[str]
    media: Path
    lib: Path

    @property
    def port(self) -> int:
        return int(self.authority.rpartition(":")[2])

    @property
    def authority(self) -> str:
        return self.server.url.removeprefix("http://").rstrip("/")

    def phone(self, agent: str = IPHONE) -> Phone:
        """A phone that is paired."""
        phone = Phone(self.authority, agent)
        answer = phone.post("/api/pair", {"code": self.server.new_code().text})
        assert answer.json == {"ok": True}, answer
        return phone

    def stranger(self) -> Phone:
        return Phone(self.authority)

    def as_new(self) -> Desk:
        """Without phones, code, events and tries, for a test that shares it with others."""
        for phone in self.server.phones():
            self.server.disconnect(phone.id)
        self.clock.time += 300
        self.events.clear()
        self.server.set_language("en")
        return self

    def groups(self, kind: str = api.EXACT) -> list[GroupInfo]:
        found: list[GroupInfo] = self.pc.call(lambda library: list(library.iter_groups(kind)))
        return found

    def group_of(self, name: str, kind: str = api.EXACT) -> GroupInfo:
        """The group that a file with this name is in."""
        return next(g for g in self.groups(kind) if name in {m.path.name for m in g.members})

    def decisions(self, group_id: int) -> dict[int, str | None]:
        group: GroupInfo = self.pc.call(lambda library: library.group(group_id))
        return {m.file_id: m.decision for m in group.members}


@contextlib.contextmanager
def open_desk(
    lib: Path, media: Path, find: Callable[[Library], None], **options: Any
) -> Iterator[Desk]:
    pc = LibraryThread(lib)
    try:

        def prepare(library: Library) -> None:
            library.add_root(media)
            library.scan()
            find(library)

        pc.call(prepare)
        clock, events = Clock(), list[str]()

        class Server(QuickServer):
            pass

        Server.clock = staticmethod(clock)
        server = Server(lib, pc.write, host="127.0.0.1", port=0, on_event=events.append, **options)
        try:
            server.start()
            yield Desk(server, pc, clock, events, media, lib)
        finally:
            server.stop()
    finally:
        pc.close()


# --- phones -----------------------------------------------------------------------------


@dataclass
class Answer:
    status: int
    headers: dict[str, str]
    body: bytes

    @property
    def json(self) -> Any:
        return json.loads(self.body)

    @property
    def error(self) -> str:
        return str(self.json["error"])


@dataclass
class Phone:
    """A browser: it keeps the cookie and sends the headers a browser sends."""

    authority: str
    agent: str = IPHONE
    token: str | None = None
    more: dict[str, str] = field(default_factory=dict)

    def get(self, path: str, **headers: str | None) -> Answer:
        return self.ask("GET", path, None, headers)

    def post(self, path: str, value: object, **headers: str | None) -> Answer:
        body = value if isinstance(value, bytes) else json.dumps(value).encode()
        known: dict[str, str | None] = {
            "Origin": f"http://{self.authority}",
            "Content-Type": "application/json",
        }
        given = {name.replace("_", "-"): value for name, value in headers.items()}
        return self.ask("POST", path, body, {**known, **given})

    def ask(
        self, method: str, path: str, body: bytes | None, headers: dict[str, str | None]
    ) -> Answer:
        """``headers`` with ``_`` for ``-``; None leaves a header out."""
        sent = {name.replace("_", "-"): v for name, v in headers.items() if v is not None}
        sent = {"User-Agent": self.agent, **sent}
        if self.token is not None and "Cookie" not in sent:
            sent["Cookie"] = f"{COOKIE}={self.token}"
        connection = http.client.HTTPConnection(self.authority, timeout=20)
        try:
            host = sent.pop("Host", self.authority)
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            if host:
                connection.putheader("Host", host)
            for name, value in sent.items():
                connection.putheader(name, value)
            if body is not None and "Content-Length" not in sent:
                connection.putheader("Content-Length", str(len(body)))
            connection.endheaders(body)
            response = connection.getresponse()
            answer = Answer(response.status, dict(response.getheaders()), response.read())
        finally:
            connection.close()
        cookie = answer.headers.get("Set-Cookie", "")
        if cookie.startswith(f"{COOKIE}="):
            self.token = cookie.partition("=")[2].partition(";")[0] or None
        return answer


def raw(authority: str, data: bytes, *, wait: float = 10.0) -> bytes:
    """Send bytes and return everything that comes back until the server closes.

    Fails when the connection is still open after ``wait`` seconds.
    """
    host, _, port = authority.rpartition(":")
    with socket.create_connection((host, int(port)), timeout=wait) as connection:
        got = b""
        with contextlib.suppress(ConnectionError):
            connection.sendall(data)
            while part := connection.recv(65536):
                got += part
        return got


def status_of(answer: bytes) -> int | None:
    """The status of a raw answer; None when the connection was just closed."""
    return int(answer.split(b" ", 2)[1]) if answer else None
