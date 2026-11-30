"""The paged group model, with fake pages and with real thumbnails."""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QListView
from pytestqt.qtbot import QtBot

from mediasift.api import BURST, EXACT, GroupInfo, GroupPage, MemberInfo, PageCursor
from mediasift.gui.groups import GroupRole, GroupsModel
from mediasift.gui.groups.model import THUMBNAIL_SIDE, decision_text, group_text, group_tooltip
from mediasift.gui.images import ImageLoader
from tests.gui.conftest import WAIT_MS
from tests.media.images import save_jpeg, scene

NOW = datetime(2024, 1, 1)


def member(
    file_id: int,
    path: str | Path | None = None,
    media_type: str = "image",
    decision: str | None = None,
) -> MemberInfo:
    return MemberInfo(
        file_id=file_id,
        path=Path(path or f"/photos/file{file_id}.jpg"),
        size=1000,
        mtime=NOW,
        media_type=media_type,
        root_id=1,
        decision=decision,
    )


def fake_group(
    group_id: int, members: tuple[MemberInfo, ...] | None = None, kind: str = EXACT
) -> GroupInfo:
    return GroupInfo(
        id=group_id,
        kind=kind,
        size=1000,
        reclaimable_bytes=1000 * (1000 - group_id % 1000),
        members=members or (member(group_id * 2), member(group_id * 2 + 1)),
    )


class FakeSource:
    """Pages out of a list by group id. ``hold`` keeps the answers until ``release``."""

    def __init__(self, groups: list[GroupInfo], hold: bool = False) -> None:
        self.groups = groups
        self.hold = hold
        self.calls: list[tuple[PageCursor | None, int]] = []
        self.held: list[tuple[GroupPage, object]] = []

    def __call__(self, cursor: PageCursor | None, limit: int, deliver: object) -> None:
        assert callable(deliver)
        self.calls.append((cursor, limit))
        start = 0 if cursor is None else cursor.group_id  # ids are 1-based, so this is the next row
        chunk = tuple(self.groups[start : start + limit])
        more = start + limit < len(self.groups)
        last = chunk[-1] if chunk else None
        page = GroupPage(
            chunk, PageCursor(last.reclaimable_bytes, last.id) if more and last else None
        )
        if self.hold:
            self.held.append((page, deliver))
        else:
            deliver(page)

    def release(self, index: int = 0) -> None:
        page, deliver = self.held.pop(index)
        assert callable(deliver)
        deliver(page)


def many(count: int) -> list[GroupInfo]:
    return [fake_group(i) for i in range(1, count + 1)]


def test_a_hundred_thousand_groups_load_one_page_at_a_time(qtbot: QtBot) -> None:
    groups = many(100_000)
    source = FakeSource(groups)
    started = time.perf_counter()
    model = GroupsModel(source, page_size=200)
    model.reload()
    assert time.perf_counter() - started < 1.0
    assert model.rowCount() == 200 and len(source.calls) == 1
    assert source.calls[0] == (None, 200)
    assert model.canFetchMore()
    model.fetchMore()
    assert model.rowCount() == 400
    assert source.calls[1][0] == PageCursor(groups[199].reclaimable_bytes, 200)
    assert len(source.calls) == 2  # nothing else was read
    index = model.index(399)
    assert model.data(index, GroupRole) is groups[399]
    assert "2 files" in str(model.data(index, Qt.ItemDataRole.DisplayRole))
    assert model.data(model.index(400), GroupRole) is None


def test_the_last_page_ends_the_fetching(qtbot: QtBot) -> None:
    source = FakeSource(many(5))
    model = GroupsModel(source, page_size=3)
    model.reload()
    assert model.rowCount() == 3 and model.canFetchMore()
    model.fetchMore()
    assert model.rowCount() == 5 and not model.canFetchMore() and not model.has_more
    model.fetchMore()
    assert len(source.calls) == 2


def test_one_request_in_flight_at_a_time(qtbot: QtBot) -> None:
    source = FakeSource(many(10), hold=True)
    model = GroupsModel(source, page_size=4)
    model.reload()
    assert model.loading and not model.canFetchMore()
    model.fetchMore()
    assert len(source.calls) == 1
    source.release()
    assert model.rowCount() == 4 and not model.loading and model.canFetchMore()


def test_a_page_from_before_a_reload_is_dropped(qtbot: QtBot) -> None:
    source = FakeSource(many(10), hold=True)
    model = GroupsModel(source, page_size=4)
    model.reload()
    model.reload()  # the first answer is stale now
    assert len(source.calls) == 2
    stale = source.held.pop(0)
    source.release()  # the answer to the second request
    assert model.rowCount() == 4
    stale[1](stale[0])  # type: ignore[operator]
    assert model.rowCount() == 4  # not doubled, and loading state untouched
    assert not model.loading


def test_reload_empties_the_rows_and_starts_over(qtbot: QtBot) -> None:
    source = FakeSource(many(10))
    model = GroupsModel(source, page_size=4)
    model.reload()
    model.fetchMore()
    assert model.rowCount() == 8
    resets: list[bool] = []
    model.modelReset.connect(lambda: resets.append(True))
    model.reload()
    assert resets and model.rowCount() == 4
    assert source.calls[-1] == (None, 4)


def test_replace_group_updates_one_row(qtbot: QtBot) -> None:
    groups = many(6)
    model = GroupsModel(FakeSource(groups), page_size=6)
    model.reload()
    changed = fake_group(3, (member(6, decision="keep"), member(7, decision="remove")))
    with qtbot.waitSignal(model.dataChanged) as signal:
        assert model.replace_group(changed)
    assert signal.args[0].row() == 2 and signal.args[1].row() == 2
    assert model.data(model.index(2), GroupRole) is changed
    assert "1 kept, 1 to remove" in str(model.data(model.index(2), Qt.ItemDataRole.DisplayRole))
    assert model.data(model.index(1), GroupRole) is groups[1]
    assert not model.replace_group(fake_group(999))


def test_a_view_asks_for_more_only_as_it_is_scrolled(qtbot: QtBot) -> None:
    source = FakeSource(many(500))
    model = GroupsModel(source, page_size=20)
    view = QListView()
    view.setModel(model)
    qtbot.addWidget(view)
    view.resize(300, 300)
    view.show()
    model.reload()
    qtbot.waitUntil(lambda: model.rowCount() >= 20)
    qtbot.wait(100)
    assert model.rowCount() < 500 and len(source.calls) < 10
    view.verticalScrollBar().setValue(view.verticalScrollBar().maximum())
    qtbot.waitUntil(lambda: model.rowCount() > 20, timeout=WAIT_MS)


def test_the_text_says_what_is_decided() -> None:
    plain = fake_group(1)
    assert "2 files" in group_text(plain)
    assert decision_text(plain) == "Nothing decided yet"
    decided = fake_group(1, (member(1, decision="keep"), member(2, decision="remove")))
    assert decision_text(decided) == "1 kept, 1 to remove"
    burst = fake_group(1, kind=BURST)
    assert decision_text(burst) == "No moment chosen yet"
    chosen = fake_group(
        1, (member(1, decision="keep"), member(2), member(3, decision="remove")), kind=BURST
    )
    assert decision_text(chosen) == "1 chosen, 2 not chosen"
    assert "remove" not in decision_text(chosen)


def test_the_tooltip_lists_the_paths_and_is_cut_for_big_groups() -> None:
    small = fake_group(1)
    assert group_tooltip(small).splitlines() == [str(m.path) for m in small.members]
    big = fake_group(2, tuple(member(i) for i in range(30)))
    lines = group_tooltip(big).splitlines()
    assert len(lines) == 13 and lines[-1] == "and 18 more"


def test_thumbnails_are_requested_only_when_asked_for(qtbot: QtBot, tmp_path: Path) -> None:
    first = save_jpeg(scene(1, (300, 200)), tmp_path / "a.jpg")
    second = save_jpeg(scene(2, (300, 200)), tmp_path / "b.jpg")
    groups = [
        fake_group(1, (member(1, first), member(2, second))),
        fake_group(2, (member(3, second), member(4, first, decision="keep"))),
    ]
    loader = ImageLoader()
    asked: list[object] = []
    original = loader.request
    loader.request = lambda path, side: (asked.append((str(path), side)), original(path, side))[1]  # type: ignore[method-assign]
    model = GroupsModel(FakeSource(groups), loader, page_size=10)
    model.reload()
    model.data(model.index(0), Qt.ItemDataRole.DisplayRole)
    model.data(model.index(0), Qt.ItemDataRole.ToolTipRole)
    assert asked == []  # text and tooltip never touch pictures
    with qtbot.waitSignal(model.dataChanged, timeout=WAIT_MS) as signal:
        icon = model.data(model.index(0), Qt.ItemDataRole.DecorationRole)
    assert asked == [(str(first), THUMBNAIL_SIDE)]
    assert isinstance(icon, QIcon)  # the neutral one while it loads
    assert signal.args[0].row() == 0 and signal.args[2] == [Qt.ItemDataRole.DecorationRole]
    loaded = model.data(model.index(0), Qt.ItemDataRole.DecorationRole)
    assert isinstance(loaded, QIcon) and loaded.cacheKey() != icon.cacheKey()
    pixmap = loaded.pixmap(THUMBNAIL_SIDE, THUMBNAIL_SIDE)
    assert max(pixmap.width(), pixmap.height()) == THUMBNAIL_SIDE
    assert len(asked) == 1  # answered from the cache
    # the second group shows the member to keep: the same file as the first group's first
    model.data(model.index(1), Qt.ItemDataRole.DecorationRole)
    assert len(asked) == 1
    loader.wait()


def test_rows_waiting_for_the_same_picture_all_change(qtbot: QtBot, tmp_path: Path) -> None:
    path = save_jpeg(scene(3, (200, 200)), tmp_path / "s.jpg")
    groups = [fake_group(i, (member(i * 2, path), member(i * 2 + 1))) for i in (1, 2)]
    loader = ImageLoader()
    model = GroupsModel(FakeSource(groups), loader, page_size=10)
    model.reload()
    rows: list[int] = []
    model.dataChanged.connect(lambda top, bottom, roles: rows.append(top.row()))
    model.data(model.index(0), Qt.ItemDataRole.DecorationRole)
    model.data(model.index(1), Qt.ItemDataRole.DecorationRole)
    qtbot.waitUntil(lambda: len(rows) == 2, timeout=WAIT_MS)
    assert sorted(rows) == [0, 1]
    loader.wait()


def test_non_pictures_and_failures_get_a_neutral_icon(qtbot: QtBot, tmp_path: Path) -> None:
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"this is not a picture")
    video = fake_group(1, (member(1, "/v/a.mp4", "video"), member(2, "/v/b.mp4", "video")))
    bad = fake_group(2, (member(3, broken), member(4, tmp_path / "missing.jpg")))
    loader = ImageLoader()
    failures: list[object] = []
    loader.failed.connect(lambda key, message: failures.append(key))
    model = GroupsModel(FakeSource([video, bad]), loader, page_size=10)
    model.reload()
    neutral = model.data(model.index(0), Qt.ItemDataRole.DecorationRole)
    assert isinstance(neutral, QIcon) and not neutral.isNull()
    again = model.data(model.index(1), Qt.ItemDataRole.DecorationRole)
    assert isinstance(again, QIcon)
    qtbot.waitUntil(lambda: bool(failures), timeout=WAIT_MS)
    loader.wait()
    after = model.data(model.index(1), Qt.ItemDataRole.DecorationRole)
    assert isinstance(after, QIcon) and after.cacheKey() == neutral.cacheKey()


def test_page_size_must_be_positive() -> None:
    with pytest.raises(ValueError):
        GroupsModel(FakeSource([]), page_size=0)
