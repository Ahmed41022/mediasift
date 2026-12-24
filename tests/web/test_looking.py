"""What a phone is shown: counts, groups page by page, and reduced pictures."""

from __future__ import annotations

import io
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from PIL import Image

from mediasift import api
from mediasift.api import MemberInfo
from mediasift.web import pictures
from mediasift.web.errors import Dropped, Refused
from mediasift.web.pictures import Pictures
from mediasift.web.views import folder_text
from tests.media.images import read_exif, save_jpeg, scene
from tests.media.video import requires_ffmpeg
from tests.web.support import CAMERA, MANY, Answer, Desk, Phone

MEMBER_KEYS = {
    *("id", "name", "folder", "type", "size", "modified", "width", "height", "duration", "fps"),
    *("bitrate", "codec", "artist", "album", "title", "track", "lossless", "decision", "by"),
    *("reason", "note", "centre", "same_as", "by_sound", "clip"),
}


@pytest.fixture
def desk(shared_desk: Desk) -> Desk:
    return shared_desk.as_new()


def test_the_counts_of_every_kind(desk: Desk) -> None:
    state = desk.phone().get("/api/state").json
    assert [kind["kind"] for kind in state["kinds"]] == list(api.KINDS)
    exact = state["kinds"][0]
    assert exact == {
        "kind": "exact",
        "groups": len(desk.groups()),
        "reclaimable": sum(g.reclaimable_bytes for g in desk.groups()),
        "gone": 0,
        "decided": 0,
        "remove_files": 0,
        "remove_bytes": 0,
    }


def test_groups_come_page_by_page_the_largest_first(desk: Desk) -> None:
    phone, seen = desk.phone(), []
    path = "/api/groups?kind=exact"
    after = ""
    while True:
        page = phone.get(path + after).json
        assert page.keys() == {"groups", "next"} and len(page["groups"]) <= 10
        seen += page["groups"]
        if page["next"] is None:
            break
        after = f"&after={page['next']}"
    expected = desk.groups()
    assert len(expected) > 10
    assert [g["id"] for g in seen] == [g.id for g in expected]
    assert [g["count"] for g in seen] == [len(g.members) for g in expected]
    for group, whole in zip(seen, expected, strict=True):
        assert group.keys() == {"id", "kind", "reclaimable", "count", "from", "undo", "members"}
        assert [m["id"] for m in group["members"]] == [m.file_id for m in whole.members][:9]
        assert all(m.keys() == MEMBER_KEYS for m in group["members"])


@pytest.mark.parametrize(
    "query",
    [
        "",
        "?",
        "?kind=",
        "?kind=EXACT",
        "?kind=exact&kind=exact",
        "?kind",
        "?kind=exact&limit=1000",
        "?kind=exact&after=",
        "?kind=exact&after=5",
        "?kind=exact&after=-1-5",
        "?kind=exact&after=5-0",
        "?kind=exact&after=5-5-5",
        "?kind=exact&after=" + "9" * 19 + "-1",
        "?after=5-5",
    ],
)
def test_a_list_that_is_asked_for_wrongly(desk: Desk, query: str) -> None:
    answer = desk.phone().get(f"/api/groups{query}")
    assert (answer.status, answer.error) == (400, "bad_request")


def test_the_furthest_cursor_is_an_empty_page(desk: Desk) -> None:
    page = desk.phone().get("/api/groups?kind=exact&after=0-" + "9" * 18).json
    assert page == {"groups": [], "next": None}


def test_a_large_group_comes_in_parts(desk: Desk) -> None:
    phone = desk.phone()
    group = next(g for g in desk.groups() if len(g.members) == MANY)
    ids = [m.file_id for m in group.members]
    for start, expected in ((0, ids[:60]), (60, ids[60:]), (5, ids[5:65]), (999_999_999, [])):
        part = phone.get(f"/api/groups/{group.id}?from={start}").json
        assert (part["from"], part["count"]) == (start, MANY)
        assert [m["id"] for m in part["members"]] == expected
    assert phone.get(f"/api/groups/{group.id}").json["from"] == 0
    for wrong in ("", "-1", "1.5", "x", "1" * 10, "1&from=2", "1&to=2"):
        assert phone.get(f"/api/groups/{group.id}?from={wrong}").error == "bad_request"
    assert phone.get("/api/groups/999999").error == "not_found"


def test_a_file_is_described_without_its_whole_path(desk: Desk) -> None:
    phone, group = desk.phone(), desk.group_of("linked.jpg")
    answer = phone.get(f"/api/groups/{group.id}")
    files = {m["name"]: m for m in answer.json["members"]}
    assert files["عطلة.jpg"]["folder"] == "Photos/رحلة"
    linked, other = files["linked.jpg"], files["holiday.jpg"]
    assert {linked["same_as"], other["same_as"]} in ({None, linked["id"]}, {None, other["id"]})
    first = group.members[0]
    shown = files[first.path.name]
    assert (shown["size"], shown["type"]) == (first.size, "image")
    assert shown["modified"] == first.mtime.isoformat(timespec="seconds")
    assert (shown["width"], shown["height"], shown["duration"]) == (600, 900, None)
    for hidden in (str(desk.media.parent), desk.media.parent.as_posix(), CAMERA, "30.04"):
        assert hidden not in answer.body.decode("ascii")
        assert hidden not in str(answer.json)


@pytest.mark.parametrize(
    ("path", "root", "text"),
    [
        ("/data/Photos/a/b/x.jpg", "/data/Photos", "Photos/a/b"),
        ("/data/Photos/x.jpg", "/data/Photos", "Photos"),
        ("/data/secret/x.jpg", "/data/Photos", "secret"),
        ("/data/secret/x.jpg", None, "secret"),
        ("/a/x.jpg", "/", "//a"),
    ],
)
def test_folder_text(path: str, root: str | None, text: str) -> None:
    assert folder_text(Path(path), None if root is None else Path(root)) == text


def test_the_reason_is_said_by_the_window(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desk.server, "_reason", lambda member: f"لأن {member.file_id}")
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    for path in (f"/api/groups/{group.id}", "/api/groups?kind=exact"):
        answer = phone.get(path).json
        found = answer if "members" in answer else answer["groups"][0]
        assert [m["reason"] for m in found["members"]] == [
            f"لأن {m['id']}" for m in found["members"]
        ]


# --- pictures ---------------------------------------------------------------------------


def picture(phone: Phone, group_id: int, file_id: int, query: str = "size=320") -> Answer:
    return phone.get(f"/api/groups/{group_id}/files/{file_id}/picture?{query}")


def opened(answer: Answer) -> Image.Image:
    assert (answer.status, answer.headers["Content-Type"]) == (200, "image/jpeg")
    return Image.open(io.BytesIO(answer.body))


def test_a_picture_is_reduced_upright_and_says_nothing_else(desk: Desk) -> None:
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    member = next(m for m in group.members if m.path.name == "holiday.jpg")
    original = member.path.read_bytes()
    assert CAMERA.encode() in original
    with Image.open(member.path) as stored:
        assert read_exif(stored)["gps"] is not None and stored.size == (900, 600)
    for size, shape in ((320, (213, 320)), (1600, (600, 900))):
        answer = picture(phone, group.id, member.file_id, f"size={size}")
        with opened(answer) as shown:
            assert shown.format == "JPEG" and shown.size == shape
            assert dict(shown.getexif()) == {}
            assert not shown.info.keys() & {"exif", "icc_profile", "comment", "photoshop", "xmp"}
        for word in (CAMERA.encode(), b"Exif", b"http://ns.adobe.com"):
            assert word not in answer.body
        assert answer.body != original


def test_a_file_of_another_group_is_not_found(desk: Desk) -> None:
    phone = desk.phone()
    group, other = desk.group_of("holiday.jpg"), desk.group_of("pair 3.jpg")
    file_id = other.members[0].file_id
    assert picture(phone, other.id, file_id).status == 200
    for group_id, wanted in ((group.id, file_id), (group.id, 999_999), (999_999, file_id)):
        answer = picture(phone, group_id, wanted)
        assert (answer.status, answer.error) == (404, "not_found")


@pytest.mark.parametrize(
    "query",
    [
        *("", "size=", "size=321", "size=0320", "size=99999", "size=-320", "size=320&size=320"),
        *("size=320&x=1", "at=1", "size=320&at=", "size=320&at=nan", "size=320&at=inf"),
        *("size=320&at=-1", "size=320&at=1e3", "size=320&at=1", "size=320&at=1."),
    ],
)
def test_a_picture_that_is_asked_for_wrongly(desk: Desk, query: str) -> None:
    """``at`` is for videos: even a good time is refused for a picture."""
    group = desk.group_of("holiday.jpg")
    answer = picture(desk.phone(), group.id, group.members[0].file_id, query)
    assert (answer.status, answer.error) == (400, "bad_request")


def test_a_damaged_and_a_missing_file_have_no_picture(desk: Desk) -> None:
    phone, group = desk.phone(), desk.group_of("broken.jpg")
    first, second = group.members
    second.path.rename(second.path.with_suffix(".away"))
    try:
        for member in (first, second):
            answer = picture(phone, group.id, member.file_id)
            assert (answer.status, answer.error) == (404, "no_picture")
    finally:
        second.path.with_suffix(".away").rename(second.path)


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_videos_and_sounds(film_desk: Desk) -> None:
    phone = film_desk.phone()
    (films,) = film_desk.groups(api.SIMILAR_VIDEO)
    shown = phone.get(f"/api/groups/{films.id}").json
    film = next(m for m in shown["members"] if m["name"] == "film.mp4")
    assert (film["type"], film["codec"], film["fps"]) == ("video", "h264", 15)
    assert film["duration"] == pytest.approx(4, abs=0.2) and film["bitrate"] > 0
    posters = {
        picture(phone, films.id, film["id"], query).body
        for query in ("size=320", "size=320&at=0.5", "size=320&at=3.5000000000001")
    }
    assert len(posters) == 3
    with opened(picture(phone, films.id, film["id"], "size=1600&at=2.0")) as frame:
        assert frame.size == (160, 120)  # never enlarged
    late = picture(phone, films.id, film["id"], "size=320&at=60")
    assert (late.status, late.error) == (400, "bad_request")

    (songs,) = film_desk.groups(api.SIMILAR_AUDIO)
    listed = phone.get(f"/api/groups?kind={api.SIMILAR_AUDIO}").json["groups"][0]["members"]
    assert listed[0]["centre"] is True and {m["codec"] for m in listed} == {"mp3"}
    by_name = {m["name"]: m["id"] for m in listed}
    with opened(picture(phone, songs.id, by_name["covered.mp3"])) as cover:
        assert cover.size == (300, 300)
    assert picture(phone, songs.id, by_name["bare.mp3"]).error == "no_picture"
    assert picture(phone, songs.id, by_name["covered.mp3"], "size=320&at=1").error == "bad_request"


# --- the cache and the places -----------------------------------------------------------


@pytest.fixture
def member(tmp_path: Path) -> MemberInfo:
    path = save_jpeg(scene(3, (400, 300)), tmp_path / "a.jpg")
    stamp = api._mtime(path.stat().st_mtime_ns)
    return MemberInfo(1, path, path.stat().st_size, stamp, "image", 1)


@pytest.fixture
def made(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[int]]:
    """How many bytes each picture that was really decoded has."""
    plain, sizes = pictures.load_jpeg, list[int]()

    def counted(path: Path, side: int, at: float | None) -> bytes:
        data = plain(path, side, at)
        sizes.append(len(data))
        return data

    monkeypatch.setattr(pictures, "load_jpeg", counted)
    return iter([sizes])  # type: ignore[arg-type]


def here() -> bool:
    return False


def test_a_picture_is_made_once_until_the_file_changes(
    member: MemberInfo, made: Iterator[list[int]]
) -> None:
    sizes = next(made)
    shop = Pictures(1.0, threading.Event())
    assert shop.jpeg(member, 320, None, here) == shop.jpeg(member, 320, None, here)
    assert len(sizes) == 1
    save_jpeg(scene(4, (500, 300)), member.path)
    shop.jpeg(member, 320, None, here)
    assert len(sizes) == 2


def test_the_cache_has_a_limit(member: MemberInfo, made: Iterator[list[int]]) -> None:
    sizes = next(made)
    small, large = 320, 1600
    first = Pictures(1.0, threading.Event())
    first.jpeg(member, small, None, here)
    first.jpeg(member, large, None, here)
    room = max(sizes)
    sizes.clear()
    shop = Pictures(1.0, threading.Event(), room=room)
    for side in (small, large, small, large):
        shop.jpeg(member, side, None, here)
        assert shop._bytes == sum(map(len, shop._kept.values())) <= room
    assert len(sizes) == 4


def test_few_pictures_are_decoded_at_once(
    tmp_path: Path, member: MemberInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock, now, most = threading.Lock(), 0, 0

    def slow(_path: Path, side: int, _at: float | None) -> bytes:
        nonlocal now, most
        with lock:
            now += 1
            most = max(most, now)
        time.sleep(0.15)
        with lock:
            now -= 1
        return b"x" * side

    monkeypatch.setattr(pictures, "load_jpeg", slow)
    shop = Pictures(10.0, threading.Event())
    threads = [
        threading.Thread(target=shop.jpeg, args=(member, side, None, here)) for side in range(1, 10)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert most == pictures.AT_ONCE


def test_a_place_is_waited_for_but_not_for_ever(
    member: MemberInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    begun, end = threading.Semaphore(0), threading.Event()

    def stuck(_path: Path, side: int, _at: float | None) -> bytes:
        begun.release()
        end.wait(20)
        return b"x"

    monkeypatch.setattr(pictures, "load_jpeg", stuck)
    stopping = threading.Event()
    shop = Pictures(0.3, stopping)
    threads = [
        threading.Thread(target=shop.jpeg, args=(member, side, None, here)) for side in range(3)
    ]
    for thread in threads:
        thread.start()
        assert begun.acquire(timeout=10)
    try:
        with pytest.raises(Refused) as caught:
            shop.jpeg(member, 320, None, here)
        assert caught.value.code == "busy"
        stopping.set()
        with pytest.raises(Dropped):
            shop.jpeg(member, 320, None, here)
    finally:
        end.set()
        for thread in threads:
            thread.join()


def test_nothing_is_decoded_for_a_phone_that_has_gone(
    member: MemberInfo, made: Iterator[list[int]]
) -> None:
    shop = Pictures(1.0, threading.Event())
    with pytest.raises(Dropped):
        shop.jpeg(member, 320, None, lambda: True)
    assert next(made) == []
    assert shop.jpeg(member, 320, None, here)  # its place was given back
