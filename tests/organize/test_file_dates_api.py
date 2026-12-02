"""The facade's template check and per-file dates, used by the window and `mediasift dates`."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from mediasift import api
from mediasift.api import Library
from tests.media.images import build_exif, save_jpeg, scene

TAKEN = datetime(2019, 3, 14, 15, 9, 26)


def test_check_template_parses_only() -> None:
    assert api.check_template("{year}/{month:02}/{name}{ext}") is None
    assert api.check_template(api.ORGANIZE_TEMPLATE) is None
    message = api.check_template("{year}/{nope}{ext}")
    assert message is not None and "nope" in message
    assert api.check_template("{year}/{name}") is not None  # must end with {ext}


def test_file_dates_reads_only_what_it_is_asked(tmp_path: Path) -> None:
    root = tmp_path / "photos"
    exif = save_jpeg(scene(1, (320, 240)), root / "DSC_0001.jpg", exif=build_exif(taken=TAKEN))
    named = save_jpeg(scene(2, (320, 240)), root / "IMG_20240601_093000.jpg")
    other = save_jpeg(scene(3, (320, 240)), root / "other.jpg", exif=build_exif(taken=TAKEN))
    outside = save_jpeg(scene(4, (64, 64)), tmp_path / "elsewhere" / "x.jpg")
    with Library.open(tmp_path / "lib") as lib:
        lib.add_root(root)
        lib.scan()
        unscanned = save_jpeg(scene(5, (64, 64)), root / "new.jpg")
        answers = lib.file_dates([exif, named, outside, unscanned])
        by_name = {a.path.name: a for a in answers}
        assert [a.path.name for a in answers] == ["DSC_0001.jpg", named.name, "x.jpg", "new.jpg"]
        assert (by_name["DSC_0001.jpg"].date, by_name["DSC_0001.jpg"].date_source) == (
            TAKEN,
            "exif",
        )
        assert by_name[named.name].date_source == "filename"
        assert by_name[named.name].date == datetime(2024, 6, 1, 9, 30)
        assert by_name["x.jpg"].problem == "not inside a folder of the library"
        assert by_name["new.jpg"].problem is not None and by_name["new.jpg"].date is None
        # A file not asked about before is read when it is asked about.
        again = lib.file_dates([other])
        assert again[0].date_source == "exif"
