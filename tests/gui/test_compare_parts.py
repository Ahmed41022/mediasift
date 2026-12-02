"""The pieces of the compare view that need no library: view arithmetic, rows, one picture."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QImage
from pytestqt.qtbot import QtBot

from mediasift.gui.compare.details import Facts, camera_text, compare_rows, differing
from mediasift.gui.compare.picture import PictureView
from mediasift.gui.compare.viewstate import MAX_ZOOM, ViewState, clamp_axis, pan, zoom_about


def test_zoom_about_keeps_the_point_under_the_pointer() -> None:
    start = ViewState(1.0, 0.5, 0.5)
    shown = (400.0, 300.0)
    anchor = (100.0, -60.0)  # pointer offset from the pane's centre
    before = (start.cx + anchor[0] / shown[0], start.cy + anchor[1] / shown[1])
    after = zoom_about(start, 2.0, anchor, shown)
    assert after.zoom == 2.0
    point = (after.cx + anchor[0] / (shown[0] * 2), after.cy + anchor[1] / (shown[1] * 2))
    assert point == pytest.approx(before)
    assert zoom_about(start, 1e6, (0, 0), shown).zoom == MAX_ZOOM


def test_pan_and_clamp() -> None:
    moved = pan(ViewState(2.0, 0.5, 0.5), (-80.0, 40.0), (800.0, 400.0))
    assert (moved.cx, moved.cy) == pytest.approx((0.6, 0.4))
    assert clamp_axis(0.9, 800, 400) == 0.75  # the picture's edge stays at the pane's edge
    assert clamp_axis(0.1, 800, 400) == 0.25
    assert clamp_axis(0.9, 300, 400) == 0.5  # smaller than the pane: centred


def test_differing_marks_the_odd_one_or_all_when_none_is_usual() -> None:
    assert differing(["a", "a"]) == (False, False)
    assert differing(["a", "a", "b"]) == (False, False, True)
    assert differing(["a", "b"]) == (True, True)
    assert differing(["a", "a", "b", "b"]) == (True, True, True, True)
    assert differing([None, "Canon"]) == (True, True)  # lost metadata is a difference


def test_camera_names_do_not_repeat_the_make() -> None:
    assert camera_text("Canon", "Canon EOS R5") == "Canon EOS R5"
    assert camera_text("Apple", "iPhone 13") == "Apple iPhone 13"
    assert camera_text(None, " ") is None


def test_rows_compare_values_not_text() -> None:
    when = datetime(2024, 5, 1, 10, 0, tzinfo=UTC)
    a = Facts(Path("/p/a.jpg"), 1_000_000, when, "image", 400, 300, camera_make="Canon")
    b = Facts(Path("/q/b.jpg"), 1_000_001, when, "image", 400, 300, camera_make="Canon")
    rows = {row.field: row for row in compare_rows([a, b])}
    assert rows["size"].differs  # one byte apart, though both read "976.6 KB"
    assert rows["size"].cells[0].text == rows["size"].cells[1].text
    assert "1,000,000" in rows["size"].cells[0].tooltip
    assert not rows["dimensions"].differs and not rows["camera"].differs
    assert not rows["gps"].differs and rows["gps"].cells[0].text == "—"
    assert rows["folder"].differs and rows["name"].differs


def test_actual_size_counts_pixels_of_the_file(qtbot: QtBot) -> None:
    view = PictureView()
    qtbot.addWidget(view)
    view.resize(200, 200)
    image = QImage(100, 50, QImage.Format.Format_RGB888)
    image.fill(0)
    view.set_image(image)
    assert view.fit_scale() == 2.0
    assert view.actual_size_zoom() == pytest.approx(0.5)  # preview pixels, file unknown
    view.set_original_size(200, 400)  # the file is 4x the preview (turned upright)
    zoom = view.actual_size_zoom()
    assert zoom == pytest.approx(2.0)
    view.set_view(ViewState(zoom or 0))
    assert view.scale() == pytest.approx(4.0)  # 4 screen pixels per preview pixel


def test_a_late_picture_and_a_resize_keep_the_wanted_centre(qtbot: QtBot) -> None:
    view = PictureView()
    qtbot.addWidget(view)
    view.resize(200, 200)
    view.set_view(ViewState(4.0, 0.3, 0.6))  # no picture yet: drawn centred
    assert (view.state.cx, view.state.cy) == (0.5, 0.5)
    image = QImage(100, 100, QImage.Format.Format_RGB888)
    image.fill(0)
    view.set_image(image)
    assert (view.state.cx, view.state.cy) == pytest.approx((0.3, 0.6))
    rect = view.picture_rect()
    centre = QPointF(100, 100) - rect.topLeft()
    assert (centre.x() / rect.width(), centre.y() / rect.height()) == pytest.approx((0.3, 0.6))


def test_the_heading_gives_one_size_only_for_identical_copies() -> None:
    from datetime import UTC, datetime
    from pathlib import Path

    from mediasift.api import EXACT, SIMILAR, GroupInfo, MemberInfo
    from mediasift.gui.compare.view import group_heading

    def member(file_id: int, size: int) -> MemberInfo:
        return MemberInfo(file_id, Path(f"{file_id}.jpg"), size, datetime.now(UTC), "image", 1)

    exact = GroupInfo(1, EXACT, 1024, 1024, (member(1, 1024), member(2, 1024)))
    assert group_heading(exact) == "2 files, 1.0 KiB each"
    similar = GroupInfo(2, SIMILAR, 1024, 512, (member(1, 1024), member(2, 2048)))
    assert group_heading(similar) == "2 files, 3.0 KiB in all"
