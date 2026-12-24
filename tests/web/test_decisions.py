"""What a phone may change, and that it changes nothing else."""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from mediasift import api
from mediasift.api import GroupInfo, Library
from mediasift.core.types import FileStatus
from mediasift.db.files import FilesRepo
from mediasift.web import PhoneServer
from mediasift.web.decisions import HISTORY
from tests.web.support import Answer, Desk, Phone


def dump(lib: Path) -> dict[str, list[tuple[Any, ...]]]:
    """Every row of every table."""
    with sqlite3.connect(f"file:{(lib / 'library.db').as_posix()}?mode=ro", uri=True) as base:
        names = [n for (n,) in base.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        found = {name: sorted(base.execute(f"SELECT * FROM {name}"), key=repr) for name in names}
    base.close()
    return found


def listing(folder: Path) -> dict[str, tuple[str, int, int]]:
    """Every file below a folder with its hash, time and number of names."""
    return {
        path.relative_to(folder).as_posix(): (
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "",
            path.stat().st_mtime_ns,
            path.stat().st_nlink if path.is_file() else 0,
        )
        for path in sorted(folder.rglob("*"))
    }


def decide(phone: Phone, group: GroupInfo, body: object) -> Answer:
    return phone.post(f"/api/groups/{group.id}/decisions", body)


def undo(phone: Phone, group: GroupInfo) -> Answer:
    return phone.post(f"/api/groups/{group.id}/undo", {})


def marks(answer: Answer) -> dict[int, tuple[str | None, str | None]]:
    return {m["id"]: (m["decision"], m["by"]) for m in answer.json["members"]}


def ids(group: GroupInfo) -> list[int]:
    return [member.file_id for member in group.members]


def test_choices_are_the_users_own(desk: Desk) -> None:
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    first, second, third, fourth = ids(group)
    answer = decide(
        phone,
        group,
        {"choices": {str(first): "keep", str(second): "remove", str(third): "undecided"}},
    )
    assert answer.status == 200 and answer.json["undo"] is True and answer.json["from"] == 0
    assert marks(answer) == {
        first: ("keep", "user"),
        second: ("remove", "user"),
        third: ("undecided", "user"),
        fourth: (None, None),
    }
    assert desk.decisions(group.id) == {i: mark[0] for i, mark in marks(answer).items()}
    assert desk.events == ["paired", "decided"]
    state = phone.get("/api/state").json["kinds"][0]
    removed = next(m.size for m in group.members if m.file_id == second)
    assert (state["decided"], state["remove_files"], state["remove_bytes"]) == (1, 1, removed)


def test_keep_does_what_the_key_of_the_window_does(desk: Desk) -> None:
    """For every kind of group there is, the same decisions as ``gui.review`` makes."""
    review = pytest.importorskip("mediasift.gui.review")
    phone = desk.phone()
    for kind in (api.EXACT, api.SIMILAR):
        for group in desk.groups(kind)[:3]:
            chosen = ids(group)[-1]
            answer = decide(phone, group, {"keep": chosen})
            expected = review.choices_for(review.KEEP_ONLY, group, chosen)
            assert desk.decisions(group.id) == expected
            assert len(expected) == len(group.members) == answer.json["count"]


def test_the_rules_of_the_window_and_the_phone_are_the_same(desk: Desk) -> None:
    review = pytest.importorskip("mediasift.gui.review")
    group = desk.group_of("holiday.jpg")
    for file_id in ids(group):
        keep_only = review.choices_for(review.KEEP_ONLY, group, file_id)
        assert api.choices_to_keep_only(group, file_id) == keep_only
    for choices in (
        {},
        dict.fromkeys(ids(group), "remove"),
        dict.fromkeys(ids(group)[1:], "remove"),
    ):
        assert api.leaves_nothing(group, choices) == review.leaves_nothing(group, choices)


def test_a_decision_that_keeps_nothing_is_refused(desk: Desk) -> None:
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    answer = decide(phone, group, {"choices": dict.fromkeys(map(str, ids(group)), "remove")})
    assert (answer.status, answer.error) == (400, "bad_request")
    first, *others = ids(group)
    assert (
        decide(phone, group, {"choices": dict.fromkeys(map(str, others), "remove")}).status == 200
    )
    assert decide(phone, group, {"choices": {str(first): "remove"}}).error == "bad_request"
    assert desk.decisions(group.id)[first] is None
    assert undo(phone, group).status == 200 and undo(phone, group).status == 404


def test_all_or_nothing(desk: Desk) -> None:
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    stranger = desk.group_of("pair 3.jpg").members[0].file_id
    first = ids(group)[0]
    assert stranger not in ids(group)
    for body, error in (
        ({"choices": {str(first): "keep", str(stranger): "keep"}}, "not_found"),
        ({"choices": {str(first): "keep", "999999": "keep"}}, "not_found"),
        ({"keep": stranger}, "not_found"),
        ({"keep": 999999}, "not_found"),
        ({"choices": {str(first): "delete"}}, "bad_request"),
        ({"choices": {str(first): None}}, "bad_request"),
        ({"choices": {str(first): ["keep"]}}, "bad_request"),
        ({"choices": {f"0{first}": "keep"}}, "bad_request"),
        ({"choices": {f" {first}": "keep"}}, "bad_request"),
        ({"choices": {"١": "keep"}}, "bad_request"),
        ({"choices": {"9" * 400: "keep"}}, "bad_request"),
        ({"choices": {}}, "bad_request"),
        ({"choices": [first]}, "bad_request"),
        ({"choices": None}, "bad_request"),
        ({"keep": str(first)}, "bad_request"),
        ({"keep": True}, "bad_request"),
        ({"keep": float(first)}, "bad_request"),
        ({"keep": -first}, "bad_request"),
        ({"keep": 10**30}, "bad_request"),
        ({"keep": None}, "bad_request"),
        ({"keep": first, "choices": {str(first): "keep"}}, "bad_request"),
        ({"keep": first, "path": "C:/"}, "bad_request"),
        ({}, "bad_request"),
    ):
        answer = decide(phone, group, body)
        assert answer.error == error, body
    assert set(desk.decisions(group.id).values()) == {None}
    assert desk.events == ["paired"] and undo(phone, group).status == 404


def test_a_group_that_was_replaced_is_not_found(desk: Desk) -> None:
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    file_id = ids(group)[0]
    assert decide(phone, group, {"keep": file_id}).status == 200
    desk.pc.call(lambda library: library.find_exact())  # a search on the PC
    assert phone.get(f"/api/groups/{group.id}").status == 404
    assert phone.get(f"/api/groups/{group.id}/files/{file_id}/picture?size=320").status == 404
    assert decide(phone, group, {"keep": file_id}).error == "not_found"
    assert undo(phone, group).error == "not_found"
    again = desk.group_of("holiday.jpg")
    assert desk.decisions(again.id)[file_id] == "keep"  # the search carried the decision over
    assert phone.get(f"/api/groups/{again.id}").json["undo"] is False


def test_a_group_whose_files_were_moved_away_vanishes_and_comes_back(desk: Desk) -> None:
    """Between two requests of the phone, the PC moves the files or scans a folder without them."""
    phone, group = desk.phone(), desk.group_of("pair 3.jpg")
    first, second = ids(group)
    before = phone.get("/api/state").json["kinds"][0]
    assert decide(phone, group, {"keep": first}).status == 200
    mine = desk.decisions(group.id)
    desk.pc.call(lambda lib: FilesRepo(lib._db).set_status([second], FileStatus.MISSING))
    path = f"/api/groups/{group.id}"
    for answer in (
        phone.get(path),
        phone.get(f"{path}/files/{first}/picture?size=320"),
        decide(phone, group, {"keep": first}),
        decide(phone, group, {"choices": {str(second): "keep"}}),
        undo(phone, group),
    ):
        assert (answer.status, answer.error) == (404, "not_found")
    listed = phone.get("/api/groups?kind=exact").json["groups"]
    assert group.id not in [g["id"] for g in listed]
    state = phone.get("/api/state").json["kinds"][0]
    assert (state["groups"], state["gone"]) == (before["groups"] - 1, 1)
    assert (state["decided"], state["remove_files"]) == (0, 0)
    desk.pc.call(lambda lib: FilesRepo(lib._db).set_status([second], FileStatus.PRESENT))
    assert desk.decisions(group.id) == mine
    assert phone.get(path).json["undo"] is True  # this phone's decision can still be taken back
    assert undo(phone, group).status == 200
    assert desk.decisions(group.id) == {first: None, second: None}


def test_a_file_that_is_gone_is_no_part_of_its_group(desk: Desk) -> None:
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    first, *others = ids(group)
    desk.pc.call(lambda lib: FilesRepo(lib._db).set_status([first], FileStatus.MISSING))
    path = f"/api/groups/{group.id}"
    assert [m["id"] for m in phone.get(path).json["members"]] == others
    assert phone.get(f"{path}/files/{first}/picture?size=320").error == "not_found"
    assert decide(phone, group, {"choices": {str(first): "keep"}}).error == "not_found"
    assert decide(phone, group, {"keep": others[0]}).json["count"] == len(others)
    desk.pc.call(lambda lib: FilesRepo(lib._db).set_status([first], FileStatus.PRESENT))
    assert desk.decisions(group.id)[first] is None


# --- taking back ------------------------------------------------------------------------


def test_undo_brings_back_what_was_there_suggestions_too(desk: Desk) -> None:
    desk.pc.call(lambda library: library.suggest(api.EXACT))
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    before = [(m.file_id, m.decision, m.decided_by, m.reason) for m in group.members]
    assert any(by == "auto" and reason for _, _, by, reason in before)
    assert phone.get(f"/api/groups/{group.id}").json["undo"] is False
    decide(phone, group, {"keep": ids(group)[-1]})
    middle = desk.decisions(group.id)
    decide(phone, group, {"choices": {str(ids(group)[0]): "undecided"}})
    assert phone.get(f"/api/groups/{group.id}").json["undo"] is True
    listed = phone.get("/api/groups?kind=exact").json["groups"]
    assert [g["id"] for g in listed if g["undo"]] == [group.id]
    first = undo(phone, group)
    assert first.json["undo"] is True and desk.decisions(group.id) == middle
    assert undo(phone, group).json["undo"] is False
    now = desk.group_of("holiday.jpg")
    assert [(m.file_id, m.decision, m.decided_by, m.reason) for m in now.members] == before
    answer = undo(phone, group)
    assert (answer.status, answer.error) == (404, "not_found")


def test_undo_takes_back_only_what_this_phone_decided(desk: Desk) -> None:
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    first, second, third, fourth = ids(group)
    decide(phone, group, {"choices": {str(first): "keep", str(second): "remove"}})
    # Meanwhile, on the PC: another choice for the second file, and one for the third.
    desk.pc.call(lambda lib: lib.decide_many(group.id, {second: "keep", third: "remove"}))
    assert undo(phone, group).status == 200
    assert desk.decisions(group.id) == {first: None, second: "keep", third: "remove", fourth: None}
    # When nothing of the phone's decision is left, there is nothing to take back.
    decide(phone, group, {"choices": {str(first): "keep"}})
    desk.pc.call(lambda lib: lib.decide(group.id, first, "remove"))
    assert undo(phone, group).error == "not_found"
    assert desk.decisions(group.id)[first] == "remove"


def test_undo_never_leaves_a_group_with_nothing_kept(desk: Desk) -> None:
    group = desk.group_of("pair 3.jpg")
    first, second = ids(group)
    desk.pc.call(lambda lib: lib.decide(group.id, first, "remove"))
    phone = desk.phone()
    decide(phone, group, {"choices": {str(first): "keep", str(second): "undecided"}})
    desk.pc.call(lambda lib: lib.decide(group.id, second, "remove"))
    assert undo(phone, group).error == "bad_request"
    assert desk.decisions(group.id) == {first: "keep", second: "remove"}


def test_fifty_decisions_are_remembered(desk: Desk) -> None:
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    file_id = str(ids(group)[0])
    for number in range(HISTORY + 5):
        choice = "keep" if number % 2 else "undecided"
        assert decide(phone, group, {"choices": {file_id: choice}}).status == 200
    taken = 0
    while undo(phone, group).status == 200:
        taken += 1
    assert taken == HISTORY


def test_two_phones_at_once(desk: Desk) -> None:
    first, second = desk.phone(), desk.phone("Android")
    mine, other = desk.group_of("holiday.jpg"), desk.group_of("pair 3.jpg")
    answers: list[int] = []

    def work(phone: Phone, group: GroupInfo) -> None:
        for file_id in ids(group) * 3:
            answers.append(decide(phone, group, {"keep": file_id}).status)
            answers.append(phone.get(f"/api/groups/{group.id}").status)

    threads = [
        threading.Thread(target=work, args=pair) for pair in ((first, mine), (second, other))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert set(answers) == {200}
    for group in (mine, other):
        assert desk.decisions(group.id)[ids(group)[-1]] == "keep"
    # Neither can take back what the other did.
    assert undo(second, mine).status == 404 and undo(first, other).status == 404
    assert undo(first, mine).status == 200 and undo(second, other).status == 200


# --- the busy PC ------------------------------------------------------------------------


def test_a_decision_the_busy_pc_did_not_take_never_happens(desk: Desk) -> None:
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    earlier = desk.group_of("pair 3.jpg")
    decide(phone, earlier, {"keep": ids(earlier)[0]})
    ran = desk.pc.ran
    with desk.pc.occupied():
        began = time.monotonic()
        answer = decide(phone, group, {"keep": ids(group)[0]})
        assert (answer.status, answer.error) == (503, "busy")
        assert undo(phone, earlier).error == "busy"
        assert time.monotonic() - began < 5
        # Looking never waits for the writer.
        assert phone.get(f"/api/groups/{group.id}").status == 200
        assert phone.get("/api/state").status == 200
    assert set(desk.decisions(group.id).values()) == {None}
    assert desk.decisions(earlier.id)[ids(earlier)[0]] == "keep"
    assert desk.pc.ran == ran + 3  # the long job and these two questions, no decision
    assert desk.events == ["paired", "decided"]
    assert undo(phone, earlier).status == 200  # it can still be taken back


def test_a_decision_that_has_begun_is_waited_for(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It takes far longer than the patience for one that has not begun."""
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    plain = Library.decide_many

    def slowly(self: Library, *args: Any, **more: Any) -> GroupInfo:
        time.sleep(desk.server.limits.saving * 2.5)
        return plain(self, *args, **more)

    monkeypatch.setattr(Library, "decide_many", slowly)
    answer = decide(phone, group, {"keep": ids(group)[0]})
    assert answer.status == 200 and desk.decisions(group.id)[ids(group)[0]] == "keep"


def test_a_waiting_decision_of_a_disconnected_phone_is_not_saved(desk: Desk) -> None:
    phone, group = desk.phone(), desk.group_of("holiday.jpg")
    answers: list[Answer] = []
    thread = threading.Thread(
        target=lambda: answers.append(decide(phone, group, {"keep": ids(group)[0]}))
    )
    with desk.pc.occupied():
        thread.start()
        time.sleep(0.2)
        desk.server.disconnect(desk.server.phones()[0].id)
    thread.join()
    assert [answer.error for answer in answers] == ["not_paired"]
    assert set(desk.decisions(group.id).values()) == {None}


def test_what_goes_wrong_is_told_without_a_word_about_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    phone, group = desk.phone(), desk.group_of("holiday.jpg")

    def broken(*_: Any, **__: Any) -> None:
        raise OSError(f"cannot open {desk.media}")

    monkeypatch.setattr(Library, "decide_many", broken)
    monkeypatch.setattr(Library, "list_groups", broken)
    for answer in (
        decide(phone, group, {"keep": ids(group)[0]}),
        phone.get("/api/groups?kind=exact"),
    ):
        assert (answer.status, answer.json) == (500, {"error": "failed"})
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 2 and all("OSError in broken" in text for text in warnings)
    assert str(desk.media) not in caplog.text


# --- nothing else -----------------------------------------------------------------------


def whole_session(desk: Desk) -> list[Answer]:
    """Every request the page can make, and some it cannot."""
    phone = desk.phone()
    group = desk.group_of("holiday.jpg")
    first = ids(group)[0]
    picture = f"/api/groups/{group.id}/files/{first}/picture"
    return [
        *(phone.get(path) for path in ("/", "/app.js", "/app.css", "/strings.json", "/icon.svg")),
        phone.get("/api/state"),
        *(phone.get(f"/api/groups?kind={kind}") for kind in api.KINDS),
        phone.get(f"/api/groups/{group.id}?from=2"),
        phone.get(f"{picture}?size=320"),
        phone.get(f"{picture}?size=1600"),
        phone.get(f"{picture}?size=1600&at=1"),
        phone.get(f"/api/groups/{desk.group_of('broken.jpg').id}"),
        decide(phone, group, {"keep": first}),
        decide(phone, group, {"choices": {str(first): "undecided"}}),
        undo(phone, group),
        decide(phone, group, {"keep": 999}),
        phone.post("/api/pair", {"code": "2222-2222"}),
        phone.post("/api/leave", {}),
        phone.get("/api/state"),
    ]


def test_a_whole_session_changes_only_decisions(desk: Desk) -> None:
    tables, files = dump(desk.lib), listing(desk.media)
    answers = whole_session(desk)
    assert {answer.status for answer in answers} == {200, 400, 401, 403, 404}
    after = dump(desk.lib)
    assert {name for name in tables if tables[name] != after[name]} == {"decisions"}
    assert after.keys() == tables.keys() and len(after["decisions"]) == 4
    assert listing(desk.media) == files


def test_nothing_secret_is_logged_or_sent(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    codes: list[str] = []
    tokens: list[str] = []
    server = desk.server
    plain = PhoneServer.new_code

    def new_code(self: PhoneServer) -> Any:
        code = plain(self)
        codes.append(code.text)
        return code

    PhoneServer.new_code = new_code  # type: ignore[method-assign]
    try:
        answers = whole_session(desk)
    finally:
        PhoneServer.new_code = plain  # type: ignore[method-assign]
    for answer in answers:
        assert str(desk.media.parent).encode() not in answer.body
        assert desk.media.parent.as_posix().encode() not in answer.body
        assert b"Traceback" not in answer.body
    phone = desk.phone()
    assert phone.token is not None
    tokens.append(phone.token)
    server.stop()
    web = [r for r in caplog.records if r.name.startswith("mediasift.web")]
    assert len(web) >= 4
    logged = caplog.text + (desk.lib / "mediasift.log").read_text(encoding="utf-8")
    said = "\n".join(record.getMessage() for record in web)
    assert codes and tokens
    for secret in (*codes, *(c.replace("-", "") for c in codes), *tokens, "2222-2222"):
        assert secret.lower() not in logged.lower()
    assert re.search(r"[\\/]|jpg|127\.0\.0\.1", said) is None
