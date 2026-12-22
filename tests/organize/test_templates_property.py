"""Property tests: any value gives valid, unique and stable paths on Windows and Linux."""

from __future__ import annotations

import itertools
import ntpath
import os
import posixpath
import random
import re
import unicodedata
from dataclasses import replace
from pathlib import Path, PurePosixPath

from hypothesis import HealthCheck, Phase, given, settings
from hypothesis import strategies as st

from mediasift.core.paths import fs_path
from mediasift.core.types import MediaMetadata, MediaType
from mediasift.organize.templates import (
    DEFAULT_TEMPLATE,
    MUSIC_TEMPLATE,
    FileFacts,
    Listing,
    MusicTags,
    NamePlanner,
    Placement,
    Template,
    name_key,
    safe_name,
    split_name,
)

# --- an independent idea of a valid name --------------------------------------------

WINDOWS_BAD = frozenset('<>:"/\\|?*') | {chr(code) for code in range(32)}
DEVICES = {"CON", "PRN", "AUX", "NUL"} | {
    f"{port}{digit}" for port in ("COM", "LPT") for digit in "123456789¹²³"
}


def check_component(name: str) -> None:
    assert name not in ("", ".", ".."), name
    assert not name.endswith((" ", ".")), name
    assert not set(name) & WINDOWS_BAD, name
    assert not any(0xD800 <= ord(char) <= 0xDFFF for char in name), name
    assert name.split(".")[0].rstrip(" ").upper() not in DEVICES, name
    assert len(name.encode("utf-8")) <= 255, name
    assert len(name.encode("utf-16-le")) // 2 <= 255, name
    assert unicodedata.is_normalized("NFC", name), name


def check_path(path: PurePosixPath) -> None:
    assert not path.is_absolute()
    for part in path.parts:
        check_component(part)
    assert posixpath.normpath(posixpath.join("/target", path.as_posix())).startswith("/target/")
    windows = ntpath.normpath(ntpath.join("C:\\target", *path.parts))
    assert windows.startswith("C:\\target\\")
    assert len(windows.split("\\")) == 2 + len(path.parts)


# --- values -------------------------------------------------------------------------

SPECIAL = [
    *'<>:"/\\|?*. ',
    *("\x00", "\x1f", "\x7f", "\x85", "\u0301", "\u0302", "\u200d", "\ufe0f", "\u202e"),
    *("😀", "\U0001f3fd", "ص", "ة", "ـ", "é", "E", "ß", "İ", "ﬀ", "\udc80", "\ud83d"),
]
CHARS = st.one_of(st.characters(), st.sampled_from(SPECIAL))
SHORT = st.text(CHARS, max_size=30)
LONG = st.lists(
    st.sampled_from(["ص", "😀", "a", "é", "e\u0301", "👨‍👩‍👧", " ", ".", "\u0301", "ـ"]),
    min_size=60,
    max_size=300,
).map("".join)
RESERVED = st.tuples(
    st.sampled_from(["CON", "con", "Nul", "aux", "COM1", "lpt9", "COM¹", "conin$", "PRN"]),
    st.sampled_from(["", ".txt", " ", " .jpg", ".tar.gz", ".", ".JPG"]),
).map("".join)
DOTTY = st.sampled_from(["", ".", "..", " ", "...", " .. ", "a.", "a ", "/", "..\\.."])
VALUES = st.one_of(SHORT, LONG, RESERVED, DOTTY)
EXTENSIONS = st.one_of(
    st.sampled_from(["", ".jpg", ".JPG", ".Mp4", ".", ". ", ".tar.gz"]),
    SHORT.map(lambda text: "." + text),
    LONG.map(lambda text: "." + text),
)
TAG_NUMBERS = st.sampled_from([None, "", "0", "3", "03", "3/12", "٣", "A1", "123456", "1/", "-1"])
DATES = st.sampled_from([None, "", "2004", "2004-05-01", "20040501", "0000", "last May"])
OPTIONAL = st.one_of(st.none(), VALUES)


def _stored(
    texts: tuple[str | None, ...], numbers: tuple[str | None, ...], compilation: bool
) -> MusicTags:
    """Tags as they come from stored metadata, where missing ones have no key."""
    artist, album, title, album_artist, genre = texts
    track, disc, date = numbers
    extra = {"album_artist": album_artist, "genre": genre, "disc": disc, "date": date}
    known = {key: value for key, value in extra.items() if value is not None}
    if compilation:
        known["compilation"] = True
    return MusicTags.of(
        MediaMetadata(artist=artist, album=album, title=title, track=track, extra=known)
    )


TAGS = st.builds(
    _stored,
    st.tuples(OPTIONAL, OPTIONAL, OPTIONAL, OPTIONAL, OPTIONAL),
    st.tuples(TAG_NUMBERS, TAG_NUMBERS, DATES),
    st.booleans(),
)
FACTS = st.builds(
    FileFacts,
    name=st.tuples(VALUES, EXTENSIONS).map("".join),
    taken_at=st.one_of(st.none(), st.datetimes()),
    media_type=st.one_of(st.none(), st.sampled_from(MediaType)),
    make=st.one_of(st.none(), VALUES),
    model=st.one_of(st.none(), VALUES),
    root=VALUES,
    tags=TAGS,
)

TEMPLATES = [
    Template.parse(text)
    for text in (
        DEFAULT_TEMPLATE,
        "{root}/{type}/{camera}/{name}{ext}",
        "{make}/{model}/{year}/{name} {counter:02}{ext}",
        "{name}/{name}{ext}",
        "{model:upper} - {name:lower}{ext:upper}",
        "{year}/{root}/{counter}{ext}",
        "x/{name}{counter} {make}{ext}",
        "{camera}{make}{model}{ext}",
    )
]
MUSIC_TEMPLATES = [
    Template.parse(text)
    for text in (
        MUSIC_TEMPLATE,
        "{genre}/{artist} - {album} ({release_year})/{disc}-{track:02} {title}{ext}",
        "{album}/Disc {disc}/{title} [{track}]{ext}",
        "{title}{ext}",
        "{track}{ext}",
        "{artist:upper}/{title}/{counter:02} {track}{ext}",
        "{year}/{albumartist}/({disc}) {title:lower} {genre}{ext}",
        "{release_year}/{album}{title}{ext}",
    )
]
MUSIC = MUSIC_TEMPLATES[0]
SIMPLE_EXTENSION = re.compile(r"\.[a-z0-9]{1,10}")


@settings(max_examples=300, deadline=None)
@given(
    template=st.sampled_from(TEMPLATES + MUSIC_TEMPLATES),
    facts=FACTS,
    number=st.integers(1, 10_000),
)
def test_every_component_is_valid_on_both_systems(
    template: Template, facts: FileFacts, number: int
) -> None:
    rendered = template.render(facts)
    for each in (1, number):
        path = rendered.path(each)
        check_path(path)
        assert len(path.parts) == len(rendered.folders) + 1
        folders = len(template.folders) + ("{year}" in template.text)
        assert len(path.parts) <= folders + 1, "a value added a folder"
    ext = split_name(facts.name)[1].lower()
    if SIMPLE_EXTENSION.fullmatch(ext):
        expected = ext.upper() if "{ext:upper}" in template.text else ext
        assert rendered.path(number).name.endswith(expected)


@settings(max_examples=100, deadline=None)
@given(template=st.sampled_from(TEMPLATES), facts=FACTS)
def test_tags_change_nothing_for_templates_that_do_not_use_them(
    template: Template, facts: FileFacts
) -> None:
    assert template.render(facts) == template.render(replace(facts, tags=MusicTags()))


@settings(max_examples=300, deadline=None)
@given(facts=FACTS)
def test_music_names_are_sensible_and_never_hidden(facts: FileFacts) -> None:
    rendered = MUSIC.render(facts)
    path = rendered.path()
    assert len(path.parts) == 3
    assert not any(part.startswith(".") for part in path.parts[:2]), "a hidden folder"
    if facts.tags.value("title") is None:
        expected = Template.parse("{name}{ext}").render(facts).path().name
        assert path.name == expected, "without a title the file keeps its own name"
    elif facts.tags.track is None:
        assert path.name == Template.parse("{title}{ext}").render(facts).path().name
        assert not path.name.startswith("."), "a hidden file"
    else:
        assert path.name.startswith(f"{facts.tags.track:02}")


@settings(max_examples=300, deadline=None)
@given(name=st.tuples(VALUES, EXTENSIONS).map("".join))
def test_safe_name_is_valid_and_stable(name: str) -> None:
    safe, _ = safe_name(name)
    check_component(safe)
    assert safe_name(safe) == (safe, ())


@settings(max_examples=200, deadline=None)
@given(text=st.one_of(SHORT, LONG, RESERVED, DOTTY))
def test_valid_fixed_names_are_accepted_unchanged(text: str) -> None:
    """A folder name that is already valid is never altered, and is accepted as a word."""
    safe, changes = safe_name(text)
    if safe == text:
        assert changes == ()
        template = Template.parse(DEFAULT_TEMPLATE, unknown_date=text)
        assert template.render(FileFacts("a.jpg")).folders == (text,)


# --- collisions ---------------------------------------------------------------------

# Few letters, so that names collide often, by case and by Unicode form as well.
CLASHING = st.tuples(
    st.lists(
        st.sampled_from(["a", "A", "b", "é", "É", "e\u0301", "ß", "ss", " ", "."]), max_size=3
    ).map("".join),
    st.sampled_from(["", ".jpg", ".JPG", ".Jpg", ".png"]),
).map("".join)
PLANNER_TEMPLATES = [
    Template.parse(text)
    for text in (
        "{name}{ext}",
        "{name}/{name}{ext}",
        "{name:lower}_{counter}{ext}",
        "{make}/{name}{ext}",
    )
]
Item = tuple[Template, FileFacts, PurePosixPath | None]


def plan(items: list[Item], files: list[str], folders: list[str]) -> list[Placement]:
    def listing(folder: PurePosixPath) -> Listing:
        return Listing(files, folders) if not folder.parts else Listing()

    planner = NamePlanner(listing)
    return [planner.place(t.render(facts), current=current) for t, facts, current in items]


def keyed(path: PurePosixPath) -> tuple[str, ...]:
    return tuple(name_key(part) for part in path.parts)


ITEMS = st.lists(
    st.tuples(
        st.sampled_from(PLANNER_TEMPLATES),
        st.builds(FileFacts, name=CLASHING, make=st.sampled_from(["Canon", "CANON", "a", "A"])),
        st.none(),
    ),
    max_size=25,
)


@settings(max_examples=300, deadline=None)
@given(
    items=ITEMS,
    files=st.lists(CLASHING, max_size=8),
    folders=st.lists(CLASHING, max_size=4),
    in_place=st.lists(CLASHING, max_size=6, unique_by=name_key),
    order=st.randoms(use_true_random=False),
)
def test_collisions_are_resolved(
    items: list[Item],
    files: list[str],
    folders: list[str],
    in_place: list[str],
    order: random.Random,
) -> None:
    existing = list(
        {name_key(safe_name(name)[0]): safe_name(name)[0] for name in in_place}.values()
    )
    staying_keys = {(name_key(name),) for name in existing}
    files = [name for name in files if (name_key(name),) not in staying_keys]
    folders = [name for name in folders if (name_key(name),) not in staying_keys]
    flat = PLANNER_TEMPLATES[0]
    staying: list[Item] = [(flat, FileFacts(name), PurePosixPath(name)) for name in existing]
    mixed = items + staying
    order.shuffle(mixed)
    on_disk = [*files, *existing]
    placed = plan(mixed, on_disk, folders)

    assert plan(mixed, on_disk, folders) == placed, "the same order gives the same names"
    file_keys = [keyed(placement.path) for placement in placed]
    assert len(set(file_keys)) == len(file_keys), "two files planned to one name"
    folder_keys = {keyed(p.path)[:depth] for p in placed for depth in range(1, len(p.path.parts))}
    assert not folder_keys & set(file_keys), "a file and a folder planned to one name"
    taken_files = {(name_key(name),) for name in on_disk}
    taken_folders = {(name_key(name),) for name in folders}
    assert not (set(file_keys) - staying_keys) & (taken_files | taken_folders)
    assert not folder_keys & (taken_files - {(name_key(name),) for name in folders})
    spellings: dict[tuple[str, ...], str] = {}
    for placement in placed:
        for depth in range(1, len(placement.path.parts)):
            prefix = placement.path.parts[:depth]
            assert spellings.setdefault(keyed(PurePosixPath(*prefix)), "/".join(prefix)) == (
                "/".join(prefix)
            ), "one folder planned in two spellings"
    for (_, _, current), placement in zip(mixed, placed, strict=True):
        if current is not None:
            assert placement.number == 1
            assert keyed(placement.path) == keyed(current)
            assert placement.in_place == (placement.path == current)


@settings(max_examples=100, deadline=None)
@given(names=st.lists(CLASHING, min_size=2, max_size=6))
def test_names_differing_in_case_only_never_share_a_place(names: list[str]) -> None:
    upper = [name.upper() for name in names]
    items: list[Item] = [(PLANNER_TEMPLATES[0], FileFacts(n), None) for n in names + upper]
    placed = plan(items, [], [])
    keys = {name_key(p.path.as_posix()) for p in placed}
    assert len(keys) == len(placed)


# --- on this system -----------------------------------------------------------------

_CASES = itertools.count()


def _os_path(path: Path) -> str:
    """Plain when short, so Windows would show any name it changes on the way in."""
    return str(path) if len(str(path)) < 240 else fs_path(path)


# No shrinking: on a failure, shrinking through real files takes minutes. The pure tests
# above check the same names and do shrink.
@settings(
    max_examples=40,
    deadline=None,
    phases=[Phase.explicit, Phase.reuse, Phase.generate],
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(
    entries=st.lists(
        st.tuples(st.sampled_from(TEMPLATES + MUSIC_TEMPLATES), FACTS), min_size=1, max_size=8
    ),
    existing=st.lists(st.tuples(VALUES, EXTENSIONS).map("".join), max_size=4),
)
def test_planned_paths_can_be_created_here(
    tmp_path: Path, entries: list[tuple[Template, FileFacts]], existing: list[str]
) -> None:
    base = tmp_path / f"case{next(_CASES)}"
    base.mkdir()
    for name in existing:
        try:
            with open(_os_path(base / safe_name(name)[0]), "x"):
                pass
        except FileExistsError:
            pass  # differs only in case from one made already, on Windows

    def listing(folder: PurePosixPath) -> Listing:
        with os.scandir(_os_path(base.joinpath(*folder.parts))) as found:
            items = list(found)
        return Listing(
            files=[e.name for e in items if not e.is_dir()],
            folders=[e.name for e in items if e.is_dir()],
        )

    planner = NamePlanner(listing)
    for template, facts in entries:
        placement = planner.place(template.render(facts))
        target = base.joinpath(*placement.path.parts)
        os.makedirs(_os_path(target.parent), exist_ok=True)
        with open(_os_path(target), "x"):
            pass
        assert placement.path.name in os.listdir(_os_path(target.parent))
