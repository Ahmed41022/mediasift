"""The "Similar videos" and "Clips" pages on a small generated library (``video_kit``).

The library: an original with a half-size, a re-encoded and a mirrored copy (the mirrored one
matches by its sound only), and a 10 s video with a clip of it from 3 s to 7 s. Videos are
made once for the module; each test works on its own library over them.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from pytestqt.qtbot import QtBot

from mediasift.api import (
    EXACT,
    SIMILAR_VIDEO,
    VIDEO_CLIP,
    GroupInfo,
    Library,
    MemberInfo,
)
from mediasift.core import ffmpeg
from mediasift.gui import i18n
from mediasift.gui.common import no_ffmpeg_text
from mediasift.gui.compare import VideoCompareView
from mediasift.gui.groups.model import members_text, thumbnail_member_path
from mediasift.gui.i18n import ar, tr
from mediasift.gui.main_window import MainWindow, use_language
from mediasift.gui.review import ReviewPage
from mediasift.gui.worker import LibraryWorker
from tests.gui.conftest import WAIT_MS
from tests.gui.review_support import decisions, make_page, open_worker, press, stored
from tests.match.video_kit import small_library
from tests.media.phone import fake_live_photo
from tests.media.video import requires_ffmpeg

WHEN = datetime(2024, 1, 1, tzinfo=UTC)


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The generated videos, made once and only read by the tests."""
    ffmpeg.configure()
    folder = tmp_path_factory.mktemp("video-pages") / "media"
    small_library(folder)
    return folder


@pytest.fixture(scope="module")
def searched(media: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A library over ``media`` with both kinds found and suggested; tests use copies."""
    folder = tmp_path_factory.mktemp("video-searched") / "library"
    with Library.open(folder) as library:
        library.add_root(media, read_only=True)
        library.scan()
        library.find_videos()
        library.find_clips()
        library.suggest(SIMILAR_VIDEO)
        library.suggest(VIDEO_CLIP)
    return folder


@pytest.fixture
def searched_worker(searched: Path, tmp_path: Path) -> Iterator[LibraryWorker]:
    copy = shutil.copytree(searched, tmp_path / "library")
    made = open_worker(copy)
    yield made
    assert made.close()


def _window(qtbot: QtBot, worker: LibraryWorker) -> MainWindow:
    window = MainWindow(worker)
    qtbot.addWidget(window)
    window.resize(1300, 850)
    window.show()
    window.refresh()
    return window


def _row_text(page: ReviewPage, row: int = 0) -> str:
    return str(page.groups.model.index(row).data(Qt.ItemDataRole.DisplayRole))


# --- without a library ---


def _member(file_id: int, *, centre: bool = False, **kw: Any) -> MemberInfo:
    return MemberInfo(file_id, Path(f"v{file_id}.mp4"), 10, WHEN, "video", 1, centre=centre, **kw)


def test_a_row_names_each_member_and_the_thumbnail_is_the_centre() -> None:
    copies = GroupInfo(
        1,
        SIMILAR_VIDEO,
        10,
        20,
        (
            _member(1, duration=4.0),
            _member(2, duration=4.2, by_sound=True),
            _member(3, duration=63.0, centre=True),
        ),
    )
    assert members_text(copies) == "1:03 · 0:04 · 0:04 sound only"
    assert thumbnail_member_path(copies) == ("v3.mp4", "video")  # not the first member
    clips = GroupInfo(
        2,
        VIDEO_CLIP,
        10,
        20,
        (_member(4, clip_range=(12.2, 27.4)), _member(5, centre=True, duration=90.0)),
    )
    assert members_text(clips) == "full video 1:30 · clip 0:12–0:27"


# --- finding ---


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_find_fills_both_pages_with_lengths_sound_only_and_clip_ranges(
    qtbot: QtBot, media: Path, tmp_path: Path
) -> None:
    folder = tmp_path / "library"
    with Library.open(folder) as library:
        library.add_root(media, read_only=True)
        library.scan()
    worker = open_worker(folder)
    try:
        window = _window(qtbot, worker)
        names = [window.nav.item(row).text() for row in range(window.nav.count())]
        assert "Similar videos" in names and "Clips" in names
        assert window.overview.buttons["videos"].text() == "Find similar videos"

        window.show_page(SIMILAR_VIDEO)
        videos = window.reviews[SIMILAR_VIDEO]
        assert isinstance(videos.compare, VideoCompareView)
        qtbot.waitUntil(lambda: videos.groups.empty.isVisibleTo(videos), timeout=WAIT_MS)
        assert videos.groups.empty.text() == tr(
            'Not searched yet. Press "{button}" on the Overview page.',
            button="Find similar videos",
        )
        assert videos.find_button.text() == "Find similar videos"
        videos.find_button.click()  # the page's own Find, a job like any other
        qtbot.waitUntil(lambda: videos.groups.model.rowCount() == 1, timeout=60_000)
        qtbot.waitUntil(
            lambda: "1 group of similar videos" in videos.message.text(), timeout=WAIT_MS
        )
        assert "Matched by their sound only (look at them before deciding): 1" in (
            videos.message.text()
        )
        lines = _row_text(videos).splitlines()
        assert lines[0].startswith("4 files")
        assert lines[2] == "0:04 · 0:04 · 0:04 · 0:04 sound only"  # the mirrored copy last

        window.show_page(VIDEO_CLIP)
        clips = window.reviews[VIDEO_CLIP]
        window.overview.buttons["clips"].click()  # the Overview's button finds them too
        qtbot.waitUntil(lambda: clips.groups.model.rowCount() == 1, timeout=60_000)
        assert _row_text(clips).splitlines()[2] == "full video 0:10 · clip 0:03–0:07"
        qtbot.waitUntil(lambda: clips.compare.group is not None, timeout=WAIT_MS)
        assert clips.compare.timeline.marks == (
            (pytest.approx(3.0, abs=0.5), pytest.approx(7.0, abs=0.5)),
        )

        # The row's thumbnail is the poster of a video, not the neutral icon.
        model = videos.groups.model
        neutral = model._neutral_icon()
        window.show_page(SIMILAR_VIDEO)
        model.data(model.index(0), Qt.ItemDataRole.DecorationRole)
        qtbot.waitUntil(
            lambda: (
                isinstance(
                    icon := model.data(model.index(0), Qt.ItemDataRole.DecorationRole), QIcon
                )
                and icon.cacheKey() != neutral.cacheKey()
            ),
            timeout=WAIT_MS,
        )
    finally:
        assert worker.close()


def test_without_ffmpeg_the_pages_say_what_to_do(qtbot: QtBot, tmp_path: Path) -> None:
    folder = tmp_path / "library"
    folder.mkdir()
    missing = (tmp_path / "nowhere" / "ffmpeg.exe").as_posix()
    config = f'[tools]\nffmpeg = "{missing}"\nffprobe = "{missing}"\n'
    (folder / "config.toml").write_text(config, encoding="utf-8")
    worker = open_worker(folder)
    try:
        window = _window(qtbot, worker)
        for kind in (SIMILAR_VIDEO, VIDEO_CLIP):
            window.show_page(kind)
            page = window.reviews[kind]
            qtbot.waitUntil(lambda p=page: p.groups.empty.isVisibleTo(p), timeout=WAIT_MS)
            problem = page.groups.ffmpeg_problem
            assert problem is not None and missing in problem
            assert page.groups.empty.text() == no_ffmpeg_text(problem)
            assert "Install FFmpeg" in page.groups.empty.text()
            assert "set [tools] ffmpeg and ffprobe in the library's config.toml" in (
                page.groups.empty.text()
            )
        clips = window.reviews[VIDEO_CLIP]
        clips.find_groups()
        qtbot.waitUntil(lambda: "Install FFmpeg" in clips.message.text(), timeout=WAIT_MS)
        assert clips.message.text().startswith("0 clips found")
        window.show_page(EXACT)  # the picture pages are not affected
        assert window.reviews[EXACT].groups.ffmpeg_problem is None
    finally:
        assert worker.close()
        ffmpeg.configure()


# --- deciding and playing ---


@pytest.mark.ffmpeg
@requires_ffmpeg
def test_keys_decide_as_for_pictures_and_space_plays(
    qtbot: QtBot, searched_worker: LibraryWorker
) -> None:
    page = make_page(qtbot, searched_worker, SIMILAR_VIDEO)
    compare = page.compare
    assert isinstance(compare, VideoCompareView)
    group = compare.group
    assert group is not None and group.members[0].centre  # the centre comes first
    sound_only = next(i for i, m in enumerate(group.members) if m.by_sound)
    assert compare.panes[sound_only].role.property("warn") is True
    assert compare.panes[sound_only].role.text().startswith("Sound only")

    press(qtbot, page, Qt.Key.Key_Right)
    assert compare.current_index == 1
    chosen = group.members[1].path.name
    press(qtbot, page, Qt.Key.Key_K)  # keep this one, mark the others to remove
    after = decisions(stored(qtbot, searched_worker, group.id))
    assert after[chosen] == ("keep", "user")
    assert all(v == ("remove", "user") for name, v in after.items() if name != chosen)
    press(qtbot, page, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert decisions(stored(qtbot, searched_worker, group.id)) == decisions(group)

    press(qtbot, page, Qt.Key.Key_Space, wait=False)  # plays, and stays on this group
    assert compare.playing and page.groups.current_group() is not None
    assert page.groups.current_group().id == group.id  # type: ignore[union-attr]
    press(qtbot, page, Qt.Key.Key_Space, wait=False)
    assert not compare.playing
    press(qtbot, page, Qt.Key.Key_J, wait=False)  # J still pages on: there is no next group
    assert page.message.text() == "This is the last group."


def test_the_apply_preview_says_what_goes_with_another_file(qtbot: QtBot, tmp_path: Path) -> None:
    media = tmp_path / "media"
    fake_live_photo(media / "A").copy_to(media / "B")
    folder = tmp_path / "library"
    with Library.open(folder) as library:
        library.add_root(media)
        library.scan()
        library.find_exact()
        stills = next(g for g in library.iter_groups(EXACT) if g.members[0].path.suffix == ".JPG")
        keep = next(m for m in stills.members if m.path.parent.name == "A")
        drop = next(m for m in stills.members if m.path.parent.name == "B")
        library.decide_many(stills.id, {keep.file_id: "keep", drop.file_id: "remove"})
    worker = open_worker(folder)
    try:
        page = make_page(qtbot, worker, EXACT)
        page.confirm = lambda *_: False
        page.open_preview()
        qtbot.waitUntil(lambda: page.confirm_button.isEnabled(), timeout=WAIT_MS)
        text = page.preview.toPlainText()
        assert str(media / "B" / "IMG_0001.MOV") in text
        assert "goes with IMG_0001.JPG: a Live Photo's movie moves with its photo" in text
        assert page.plan_label.text().startswith("2 files in")  # the still and its movie
    finally:
        assert worker.close()


@pytest.fixture
def arabic() -> Iterator[None]:
    use_language(i18n.ARABIC)
    yield
    use_language(i18n.ENGLISH)


@pytest.mark.usefixtures("arabic")
@pytest.mark.ffmpeg
@requires_ffmpeg
def test_the_arabic_window_keeps_the_timeline_left_to_right(
    qtbot: QtBot, searched_worker: LibraryWorker
) -> None:
    window = _window(qtbot, searched_worker)
    window.show_page(VIDEO_CLIP)
    assert window.nav.currentItem().text() == ar.CATALOG["Clips"]
    page = window.reviews[VIDEO_CLIP]
    compare = page.compare
    assert isinstance(compare, VideoCompareView)
    qtbot.waitUntil(lambda: compare.group is not None, timeout=WAIT_MS)
    qtbot.waitUntil(lambda: compare.ready, timeout=WAIT_MS)
    assert window.isRightToLeft() and page.isRightToLeft() and compare.isRightToLeft()
    timeline = compare.timeline
    assert not timeline.isRightToLeft()
    [(start, end)] = timeline.marks
    assert timeline.x_of(0) < timeline.x_of(start) < timeline.x_of(end)
    assert compare.back_button.x() < compare.forward_button.x() < timeline.x()
    assert compare.panes[0].x() > compare.panes[1].x()  # the full video first, on the right
    assert ar.CATALOG["Play"] == compare.play_button.text()
    assert compare.shown_times()[1] == 0.0  # the clip at its start, beside the long video
