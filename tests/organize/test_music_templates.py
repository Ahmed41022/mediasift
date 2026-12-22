"""The music fields of name templates: values, missing tags, and tags that are no names."""

from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import Any

import pytest

from mediasift.organize.templates import (
    MUSIC_TEMPLATE,
    ChangeKind,
    FileFacts,
    MusicTags,
    RenderedPath,
    Template,
    TemplateError,
    tag_number,
    tag_total,
    tag_year,
)
from tests.organize.music_kit import metadata

SONG: dict[str, Any] = {
    "artist": "Pink Floyd",
    "album": "The Wall",
    "title": "Mother",
    "track": "6/13",
    "disc": "1/2",
    "genre": "Rock",
    "date": "1979-11-30",
}


def render(template: str, name: str = "x.MP3", **tags: Any) -> RenderedPath:
    return Template.parse(template).render(FileFacts(name, tags=MusicTags.of(metadata(**tags))))


def path(template: str, name: str = "x.MP3", **tags: Any) -> str:
    return render(template, name, **tags).path().as_posix()


def without(*names: str) -> dict[str, Any]:
    return {name: value for name, value in SONG.items() if name not in names}


# --- values ---------------------------------------------------------------------------


def test_every_field_has_its_value() -> None:
    assert path(MUSIC_TEMPLATE, **SONG) == "Pink Floyd/The Wall/06 Mother.mp3"
    template = "{genre:upper}/{artist:lower}/{release_year}/{disc}-{track:03}{ext}"
    assert path(template, **SONG) == "ROCK/pink floyd/1979/1-006.mp3"


def test_year_stays_the_date_of_the_file() -> None:
    template = Template.parse("{year}/{release_year}/{name}{ext}")
    facts = FileFacts("x.mp3", datetime(2020, 5, 1), tags=MusicTags.of(metadata(**SONG)))
    assert template.render(facts).path().as_posix() == "2020/1979/x.mp3"


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        ({"artist": "A", "album_artist": "B"}, "B"),
        ({"artist": "A", "album_artist": "B", "compilation": True}, "B"),
        ({"artist": "A"}, "A"),
        ({"artist": "A", "compilation": False}, "A"),
        ({"artist": "A", "compilation": True}, "Various Artists"),
        ({"artist": "A", "album_artist": "  ", "compilation": True}, "Various Artists"),
        ({"album": "X"}, "Unknown artist"),
    ],
)
def test_album_artist_falls_back(tags: dict[str, Any], expected: str) -> None:
    assert path("{albumartist}/{name}{ext}", **tags) == f"{expected}/x.mp3"


@pytest.mark.parametrize(
    ("text", "number", "total"),
    [
        ("3", 3, None),
        ("03", 3, None),
        ("3/12", 3, 12),
        (" 3 / 12 ", 3, 12),
        ("3 of 12", 3, None),
        ("٣", 3, None),
        ("0", None, None),
        ("0/12", None, 12),
        ("3/0", 3, None),
        ("/12", None, None),
        ("A1", None, None),
        ("-1", None, None),
        ("", None, None),
        (None, None, None),
        ("9" * 5000, None, None),
    ],
)
def test_track_numbers(text: str | None, number: int | None, total: int | None) -> None:
    assert tag_number(text) == number
    assert tag_total(text) == total


@pytest.mark.parametrize(
    ("text", "year"),
    [
        ("2004", 2004),
        ("2004-05-01T07:00:00Z", 2004),
        ("20040501", 2004),
        ("01/05/2004", 2004),
        ("May 2004", 2004),
        ("0000", None),
        ("0000-00-00", None),
        ("04", None),
        ("123456", None),
        ("unknown", None),
        (None, None),
    ],
)
def test_release_year(text: str | None, year: int | None) -> None:
    assert tag_year(text) == year


# --- missing tags ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("missing", "expected"),
    [
        (("track",), "Pink Floyd/The Wall/Mother.mp3"),
        (("title",), "Pink Floyd/The Wall/My Song.mp3"),
        (("track", "title"), "Pink Floyd/The Wall/My Song.mp3"),
        (("album",), "Pink Floyd/Unknown album/06 Mother.mp3"),
        (("artist",), "Unknown artist/The Wall/06 Mother.mp3"),
        (tuple(SONG), "Unknown artist/Unknown album/My Song.mp3"),
    ],
)
def test_a_missing_tag_gives_a_sensible_name(missing: tuple[str, ...], expected: str) -> None:
    rendered = render(MUSIC_TEMPLATE, "My Song.mp3", **without(*missing))
    assert rendered.path().as_posix() == expected
    reported = {c.where for c in rendered.changes if c.kind is ChangeKind.NO_TAG}
    assert reported >= {name for name in missing if name in ("track", "title", "album")}


@pytest.mark.parametrize("value", ["", "  ", ".", "..", " . ", "\x00\x00", "\u200f", "\t\n"])
def test_a_tag_with_nothing_to_see_is_missing(value: str) -> None:
    tags = {**SONG, "title": value, "album": value}
    assert path(MUSIC_TEMPLATE, "a.mp3", **tags) == "Pink Floyd/Unknown album/a.mp3"


@pytest.mark.parametrize(
    ("template", "missing", "expected"),
    [
        # In brackets: the brackets go with it.
        ("{album} ({release_year})/{title}{ext}", ("date",), "The Wall/Mother.mp3"),
        ("{title} [{release_year} mix]{ext}", ("date",), "Mother.mp3"),
        ("[{disc}] {title}{ext}", ("disc",), "Mother.mp3"),
        ("{artist} ({release_year}) - {title}{ext}", ("date",), "Pink Floyd - Mother.mp3"),
        ("{title} - ({release_year}){ext}", ("date",), "Mother.mp3"),
        ("({album}) ({release_year}) {title}{ext}", ("date",), "(The Wall) Mother.mp3"),
        ("{title} ({disc}-{track}){ext}", ("disc",), "Mother (6).mp3"),
        ("{title} ({disc}-{track}){ext}", ("track",), "Mother (1).mp3"),
        ("{title} ({disc}-{track}){ext}", ("disc", "track"), "Mother.mp3"),
        ("({artist} {disc}) {title}{ext}", ("disc",), "(Pink Floyd) Mother.mp3"),
        # Otherwise: the text up to the next field.
        ("{release_year} - {album}/{title}{ext}", ("date",), "The Wall/Mother.mp3"),
        ("{disc}-{track:02} {title}{ext}", ("disc",), "06 Mother.mp3"),
        ("{disc}-{track:02} {title}{ext}", ("track",), "1-Mother.mp3"),
        ("{disc}-{track:02} {title}{ext}", ("track", "disc"), "Mother.mp3"),
        ("{artist} - {track:02} - {title}{ext}", ("track",), "Pink Floyd - Mother.mp3"),
        # At the end: the text before it too.
        ("{title} - {track:02}{ext}", ("track",), "Mother.mp3"),
        ("{album} CD{disc}/{title}{ext}", ("disc",), "The Wall/Mother.mp3"),
        # Nothing left: no such folder, or the file's own name.
        ("{album}/Disc {disc}/{title}{ext}", ("disc",), "The Wall/Mother.mp3"),
        ("{album}/Disc {disc}/{title}{ext}", (), "The Wall/Disc 1/Mother.mp3"),
        ("Track {track:02}{ext}", ("track",), "x.mp3"),
        ("{track:02}_{counter}{ext}", ("track",), "x1.mp3"),
        ("{genre}/{title}/{name}{ext}", ("genre", "title"), "Unknown genre/Unknown title/x.mp3"),
    ],
)
def test_a_missing_number_takes_its_text_along(
    template: str, missing: tuple[str, ...], expected: str
) -> None:
    assert path(template, **without(*missing)) == expected


def test_a_missing_date_and_missing_tags_together() -> None:
    template = "{year}/{artist}/{track:02} {title}{ext}"
    assert path(template) == "Unknown date/Unknown artist/x.mp3"
    assert path("{artist}/{year} {title}{ext}", **SONG) == "Pink Floyd/Unknown date/x.mp3"


# --- tags that are no names -----------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("AC/DC", "AC_DC"),
        ("..\\..\\Windows", "_.._Windows"),
        ("../../etc", "_.._etc"),
        ("CON", "_CON"),
        ("nul.txt", "_nul.txt"),
        ("R.E.M.", "R.E.M"),
        ("Why?", "Why_"),
        ("  Fairuz \x00", "Fairuz"),
        ("😀 emoji", "😀 emoji"),
        ("مُحَمَّد عَبْدُه", unicodedata.normalize("NFC", "مُحَمَّد عَبْدُه")),
        ("ص" * 300, "ص" * 127),
        # A name that starts with a dot is hidden, and scans skip it.
        ("...And Justice for All", "And Justice for All"),
        (".38 Special", "38 Special"),
        (".CON", "_CON"),
    ],
)
def test_a_tag_is_one_safe_folder(value: str, expected: str) -> None:
    rendered = render("{artist}/{title}{ext}", artist=value, title=value)
    folder, name = rendered.path().parts
    assert folder == expected
    assert name.endswith(".mp3") and not name.startswith(".")
    assert len(name.encode()) <= 255


def test_dots_in_the_middle_of_a_name_stay() -> None:
    assert path("{track:02} {title}{ext}", track="1", title="...Baby") == "01 ...Baby.mp3"
    rendered = render("{title}{ext}", title="...Baby")
    assert [c.kind for c in rendered.changes] == [ChangeKind.HIDDEN]
    assert "hidden" in rendered.changes[0].describe()


@pytest.mark.parametrize("template", ["{track:2}{ext}", "{title:02}{ext}", "{tracks}{ext}"])
def test_formats_are_checked_like_the_other_fields(template: str) -> None:
    with pytest.raises(TemplateError):
        Template.parse(template)
