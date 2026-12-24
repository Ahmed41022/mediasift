"""The compare view on a real library: synchronised zoom and pan, differences, late answers."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QWheelEvent
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.qtbot import QtBot

from mediasift.api import SIMILAR, FileDetails, GroupInfo, Library, MemberInfo
from mediasift.gui.compare import PREVIEW_SIDE, CompareView
from mediasift.gui.compare.details import DIFFERS_ROLE
from mediasift.gui.compare.pane import badge_text, not_shown_text
from mediasift.gui.compare.picture import PictureView
from mediasift.gui.compare.viewstate import STEP
from mediasift.gui.images import ImageLoader, Key
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.media.images import build_exif, save_jpeg, scene

TAKEN = datetime(2024, 5, 1, 10, 0, 0)


@dataclass(frozen=True)
class Made:
    folder: Path
    pair: GroupInfo  # one scene at 480x360 (Canon) and at 240x180 (Apple)
    other: GroupInfo  # another scene, twice at 400x300


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> Made:
    """A library with two groups of similar pictures, built once for this module."""
    base = tmp_path_factory.mktemp("compare")
    media = base / "media"
    canon = build_exif(taken=TAKEN, make="Canon", model="Canon EOS R5")
    phone = build_exif(taken=TAKEN, make="Apple", model="iPhone 13")
    save_jpeg(scene(5, (480, 360)), media / "camera" / "IMG_0001.jpg", exif=canon)
    save_jpeg(scene(5, (240, 180)), media / "chat" / "IMG-WA0001.jpg", quality=70, exif=phone)
    save_jpeg(scene(11, (400, 300)), media / "trip" / "a.jpg", quality=92)
    save_jpeg(scene(11, (400, 300)), media / "trip" / "b.jpg", quality=60)
    folder = base / "lib"
    with Library.open(folder) as library:
        library.add_root(media)
        library.scan()
        library.find_similar()
        groups = library.list_groups(SIMILAR).groups
    assert len(groups) == 2, groups
    pair = next(g for g in groups if any(m.path.name == "IMG_0001.jpg" for m in g.members))
    other = next(g for g in groups if g is not pair)
    # Members in a known order: the big original first.
    pair = replace(pair, members=tuple(sorted(pair.members, key=lambda m: -m.size)))
    return Made(folder, pair, other)


@pytest.fixture
def worker(qtbot: QtBot, made: Made) -> Iterator[LibraryWorker]:
    started = LibraryWorker.for_path(made.folder)
    with qtbot.waitSignal(started.opened, timeout=WAIT_MS):
        started.start()
    yield started
    assert started.close()


def make_view(qtbot: QtBot, worker: LibraryWorker, **kwargs: Any) -> CompareView:
    view = CompareView(worker, **kwargs)
    qtbot.addWidget(view)
    view.resize(1000, 700)
    view.show()
    return view


@pytest.fixture
def view(qtbot: QtBot, worker: LibraryWorker) -> Iterator[CompareView]:
    made_view = make_view(qtbot, worker)
    yield made_view
    made_view.loader.wait()


def show_loaded(qtbot: QtBot, view: CompareView, group: GroupInfo) -> None:
    """Show ``group`` and wait for its pictures and details."""
    view.show_group(group)
    qtbot.waitUntil(
        lambda: all(p.picture.has_picture for p in view.panes) and bool(view.details),
        timeout=WAIT_MS,
    )


def wheel(widget: QWidget, steps: int, pos: QPointF, *, ctrl: bool) -> None:
    modifiers = Qt.KeyboardModifier.ControlModifier if ctrl else Qt.KeyboardModifier.NoModifier
    event = QWheelEvent(
        pos,
        widget.mapToGlobal(pos),
        QPoint(),
        QPoint(0, 120 * steps),
        Qt.MouseButton.NoButton,
        modifiers,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(widget, event)


def drag(qtbot: QtBot, widget: QWidget, start: QPoint, end: QPoint) -> None:
    qtbot.mousePress(widget, Qt.MouseButton.LeftButton, pos=start)
    middle = (start + end) / 2
    qtbot.mouseMove(widget, middle)
    qtbot.mouseMove(widget, end)
    qtbot.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=end)


def pictures(view: CompareView) -> list[PictureView]:
    return [pane.picture for pane in view.panes]


def point_under(picture: PictureView, pos: QPointF) -> tuple[float, float]:
    rect = picture.picture_rect()
    return ((pos.x() - rect.left()) / rect.width(), (pos.y() - rect.top()) / rect.height())


# --- zoom and pan ---


def test_zoom_on_one_pane_zooms_every_pane_relatively(
    qtbot: QtBot, view: CompareView, made: Made
) -> None:
    show_loaded(qtbot, view, made.pair)
    big, small = pictures(view)
    assert big.picture_size().width() == 480 and small.picture_size().width() == 240
    assert small.fit_scale() == pytest.approx(2 * big.fit_scale(), rel=0.02)
    pos = QPointF(big.width() * 0.7, big.height() * 0.4)
    under = point_under(big, pos)
    with qtbot.assertNotEmitted(small.view_changed):
        wheel(big, 2, pos, ctrl=True)
    assert big.state.zoom == pytest.approx(STEP**2)
    assert small.state == big.state
    assert view.view_state == big.state
    assert point_under(big, pos) == pytest.approx(under, abs=1e-3)  # zoomed about the pointer
    # The same relative view is a different number of pixels in each pane.
    assert small.scale() == pytest.approx(2 * big.scale(), rel=0.02)

    qtbot.keyClick(view, Qt.Key.Key_Plus)
    assert big.state.zoom == pytest.approx(STEP**3) and small.state.zoom == big.state.zoom
    qtbot.keyClick(view, Qt.Key.Key_Minus)
    view.zoom_out()
    assert big.state.zoom == pytest.approx(STEP) and small.state.zoom == big.state.zoom


def test_panning_one_pane_moves_the_others_to_the_same_centre(
    qtbot: QtBot, view: CompareView, made: Made
) -> None:
    show_loaded(qtbot, view, made.pair)
    big, small = pictures(view)
    view.zoom_in()
    view.zoom_in()
    view.zoom_in()
    assert (big.state.cx, big.state.cy) == (0.5, 0.5)
    with qtbot.assertNotEmitted(view.member_activated), qtbot.assertNotEmitted(big.view_changed):
        drag(qtbot, small, QPoint(150, 150), QPoint(110, 170))
    assert small.state.cx > 0.5 and small.state.cy < 0.5  # dragged left and down
    assert (big.state.cx, big.state.cy) == pytest.approx((small.state.cx, small.state.cy))
    assert big.state.zoom == small.state.zoom

    before = big.state
    wheel(big, -1, QPointF(50, 50), ctrl=False)  # a plain wheel scrolls the picture
    assert big.state.cy > before.cy and big.state.zoom == before.zoom
    assert small.state.cy == pytest.approx(big.state.cy)


def test_fit_and_actual_size(qtbot: QtBot, view: CompareView, made: Made) -> None:
    show_loaded(qtbot, view, made.pair)
    big, small = pictures(view)
    view.set_current(1)
    qtbot.mouseClick(view.buttons["compareActual"], Qt.MouseButton.LeftButton)
    assert small.scale() == pytest.approx(1.0)  # one pixel of the 240 px file per pixel
    assert big.state.zoom == pytest.approx(small.state.zoom)  # the other follows relatively
    assert big.scale() == pytest.approx(0.5, rel=0.02)
    view.set_current(0)
    view.actual_size()
    assert big.scale() == pytest.approx(1.0)
    qtbot.mouseClick(view.buttons["compareFit"], Qt.MouseButton.LeftButton)
    for picture in (big, small):
        assert (picture.state.zoom, picture.state.cx, picture.state.cy) == (1.0, 0.5, 0.5)


# --- details ---


def test_the_table_marks_what_differs_and_only_that(
    qtbot: QtBot, view: CompareView, made: Made
) -> None:
    show_loaded(qtbot, view, made.pair)
    table = view.table
    assert table.columnCount() == 2
    for field in ("dimensions", "camera", "size", "name", "folder"):
        for column in (0, 1):
            item = table.cell(field, column)
            assert item is not None and item.data(DIFFERS_ROLE) is True, field
            assert item.text().startswith("≠ ") and item.font().bold()
            assert "Differs from the other files." in item.toolTip()
    dims = table.cell("dimensions", 0)
    assert dims is not None and "480 × 360" in dims.text()
    camera = table.cell("camera", 1)
    assert camera is not None and camera.text() == "≠ Apple iPhone 13"
    for field in ("taken", "type", "gps"):
        item = table.cell(field, 0)
        assert item is not None and item.data(DIFFERS_ROLE) is False, field
        assert not item.text().startswith("≠") and not item.font().bold()
    gps = table.cell("gps", 1)
    assert gps is not None and gps.text() == "—"
    taken = table.cell("taken", 0)
    assert taken is not None and taken.text() == "2024-05-01 10:00:00"


# --- what is not a picture ---


def member(file_id: int, path: Path, media_type: str = "image", **kw: Any) -> MemberInfo:
    when = datetime(2024, 1, 1, tzinfo=UTC)
    return MemberInfo(file_id, path, 100, when, media_type, 1, **kw)


def test_a_broken_picture_or_a_video_shows_why(
    qtbot: QtBot, view: CompareView, tmp_path: Path
) -> None:
    good = save_jpeg(scene(3, (120, 90)), tmp_path / "good.jpg")
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"\xff\xd8\xff\xe0 not a picture")
    group = GroupInfo(
        900,
        SIMILAR,
        100,
        200,
        (member(1, good), member(2, broken), member(3, tmp_path / "clip.mp4", "video")),
    )
    view.show_group(group)
    good_pane, broken_pane, video_pane = view.panes
    # A video shows its poster frame; this one is not there, so it says why.
    qtbot.waitUntil(lambda: video_pane.message_text.startswith("This picture cannot be shown"))
    assert not_shown_text("audio") != not_shown_text("image")
    qtbot.waitUntil(lambda: broken_pane.message_text.startswith("This picture cannot be shown"))
    qtbot.waitUntil(lambda: good_pane.picture.has_picture, timeout=WAIT_MS)
    assert good_pane.message_text == "" and not broken_pane.picture.has_picture
    assert broken_pane.message_text != "This picture cannot be shown: "


# --- late answers ---


class HeldWorker(LibraryWorker):
    """Keeps the work it is given, so a test answers it when and in the order it likes."""

    def __init__(self) -> None:
        super().__init__(self._never)
        self.calls: list[tuple[Any, Callable[[Any], None] | None]] = []

    @staticmethod
    def _never() -> Library:
        raise AssertionError("this worker never opens a library")

    def submit(
        self,
        label: str,
        work: Any,
        *,
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
        quiet: bool = False,
    ) -> int:
        self.calls.append((work, on_done))
        return len(self.calls)


class HeldLoader(ImageLoader):
    """Decodes nothing: the test sends ``loaded`` itself."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[Key] = []

    def request(self, path: str | Path, max_side: int) -> Key:
        key = self.key(path, max_side)
        self.asked.append(key)
        return key


def blank(width: int, height: int) -> QImage:
    image = QImage(width, height, QImage.Format.Format_RGB888)
    image.fill(0)
    return image


def details_for(group: GroupInfo, camera: str) -> tuple[FileDetails, ...]:
    return tuple(
        FileDetails(
            m.file_id, m.path, m.size, m.mtime, m.media_type, "present", 1, camera_make=camera
        )
        for m in group.members
    )


def test_late_answers_for_an_earlier_group_are_ignored(qtbot: QtBot, tmp_path: Path) -> None:
    worker, loader = HeldWorker(), HeldLoader()
    view = make_view(qtbot, worker, loader=loader)
    first = GroupInfo(
        1,
        SIMILAR,
        100,
        100,
        tuple(member(i, tmp_path / f"old{i}.jpg", decision="remove") for i in (1, 2)),
    )
    second = GroupInfo(
        2,
        SIMILAR,
        100,
        100,
        tuple(member(i, tmp_path / f"new{i}.jpg", decision="keep") for i in (3, 4)),
    )
    view.show_group(first)
    view.show_group(second)
    # The second group's answers come first, then the first group's, late.
    _, done_second = worker.calls[1]
    _, done_first = worker.calls[0]
    assert done_first is not None and done_second is not None
    done_second(details_for(second, "New"))
    for m in second.members:
        loader.loaded.emit(loader.key(m.path, PREVIEW_SIDE), blank(80, 40))
    done_first(details_for(first, "Old"))
    for m in first.members:
        loader.loaded.emit(loader.key(m.path, PREVIEW_SIDE), blank(50, 50))

    assert [p.member.file_id for p in view.panes] == [3, 4]
    assert [p.picture.picture_size().width() for p in view.panes] == [80, 80]
    assert all(p.badge.text() == badge_text("keep", None) for p in view.panes)
    camera = view.table.cell("camera", 0)
    assert camera is not None and camera.text() == "New"
    assert view.details and all(d is not None and d.camera_make == "New" for d in view.details)


def test_quick_switching_on_a_real_worker_ends_on_the_last_group(
    qtbot: QtBot, view: CompareView, made: Made
) -> None:
    view.show_group(made.pair)
    show_loaded(qtbot, view, made.other)
    view.loader.wait()
    qtbot.wait(50)  # let any answer for the first group arrive, to be dropped
    assert [p.member.file_id for p in view.panes] == [m.file_id for m in made.other.members]
    assert all(p.picture.picture_size().width() == 400 for p in view.panes)
    camera = view.table.cell("camera", 0)
    assert camera is not None and camera.text() == "—"


# --- for the keyboard review ---


def test_update_decisions_keeps_the_pictures(qtbot: QtBot, tmp_path: Path) -> None:
    worker, loader = HeldWorker(), HeldLoader()
    view = make_view(qtbot, worker, loader=loader)
    group = GroupInfo(
        7, SIMILAR, 100, 100, (member(1, tmp_path / "a.jpg"), member(2, tmp_path / "b.jpg"))
    )
    view.show_group(group)
    for m in group.members:
        loader.loaded.emit(loader.key(m.path, PREVIEW_SIDE), blank(60, 40))
    view.zoom_in()
    asked, zoom = len(loader.asked), view.view_state.zoom
    decided = replace(
        group,
        members=(
            replace(group.members[1], decision="keep", decided_by="user"),
            replace(group.members[0], decision="remove", decided_by="auto", reason="smaller copy"),
        ),
    )
    view.update_decisions(decided)
    first, second = view.panes
    assert first.badge.text() == "✗ Remove (suggested)" and first.reason.text() == "smaller copy"
    assert second.badge.text() == "✓ Keep (your choice)"
    assert first.reason.isHidden() is False and second.reason.isHidden()
    assert len(loader.asked) == asked and view.view_state.zoom == zoom
    assert all(p.picture.has_picture for p in view.panes)
    assert [m.file_id for m in view.members()] == [1, 2]  # the order on screen stays
    assert view.members()[0].decision == "remove"
    view.update_decisions(replace(decided, id=8, members=()))  # not the group shown
    assert view.group is not None and view.group.id == 7


def test_click_activates_and_set_current_frames_and_scrolls(
    qtbot: QtBot, view: CompareView, made: Made
) -> None:
    show_loaded(qtbot, view, made.pair)
    assert view.current_index == 0 and view.panes[0].is_current
    second = view.panes[1]
    with qtbot.waitSignal(view.member_activated) as got:
        qtbot.mouseClick(second.picture, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    assert got.args == [second.member.file_id]
    assert view.current_index == 1 and second.is_current and not view.panes[0].is_current
    with qtbot.waitSignal(view.member_activated) as got:
        qtbot.mouseClick(view.panes[0].name, Qt.MouseButton.LeftButton)
    assert got.args == [view.panes[0].member.file_id] and view.current_index == 0

    view.resize(420, 600)  # two panes of at least 240 px no longer fit: the row scrolls
    qtbot.waitUntil(lambda: view.scroll_area.horizontalScrollBar().maximum() > 0)
    bar = view.scroll_area.horizontalScrollBar()
    bar.setValue(0)
    view.set_current(1)
    assert view.panes[1].is_current and bar.value() > 0
    view.set_current(5)  # no such pane: nothing changes
    assert view.current_index == 1


def test_no_group_clears_the_view(qtbot: QtBot, view: CompareView, made: Made) -> None:
    show_loaded(qtbot, view, made.pair)
    view.show_group(None)
    assert view.panes == [] and view.members() == () and view.current_index == -1
    assert view.table.rowCount() == 0
    assert not view.buttons["compareFit"].isEnabled()
    assert view.text.text() == "Choose a group to compare its files."
