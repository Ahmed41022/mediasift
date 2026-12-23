"""Name templates by example: every field, every refusal, cleaning and collisions."""

from __future__ import annotations

import unicodedata
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

import pytest

from mediasift.core.errors import ConfigError
from mediasift.core.types import MediaType
from mediasift.organize.templates import (
    DEFAULT_TEMPLATE,
    NAME_LIMIT,
    ChangeKind,
    FileFacts,
    Listing,
    NamePlanner,
    RenderedPath,
    Template,
    TemplateError,
    camera_name,
    name_key,
    safe_name,
    split_name,
)

WHEN = datetime(2024, 3, 5, 7, 8, 9)


def render(template: str, name: str = "IMG_0001.JPG", **facts: Any) -> RenderedPath:
    return Template.parse(template).render(FileFacts(name, **facts))


def path(template: str, name: str = "IMG_0001.JPG", **facts: Any) -> str:
    return render(template, name, **facts).path().as_posix()


def kinds(rendered: RenderedPath, number: int = 1) -> set[ChangeKind]:
    return {c.kind for c in (*rendered.changes, *rendered.file_name(number)[1])}


# --- fields -------------------------------------------------------------------------


def test_default_template() -> None:
    assert path(DEFAULT_TEMPLATE, taken_at=WHEN) == "2024/03/2024-03-05 07.08.09.jpg"


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("{year}{ext}", "2024.jpg"),
        ("{month}{ext}", "3.jpg"),
        ("{month:02}{ext}", "03.jpg"),
        ("{day}-{day:03}{ext}", "5-005.jpg"),
        ("{hour}h{hour:02}{ext}", "7h07.jpg"),
        ("{minute:02}{ext}", "08.jpg"),
        ("{second}{ext}", "9.jpg"),
        ("{year:05}{ext}", "02024.jpg"),
    ],
)
def test_date_fields(template: str, expected: str) -> None:
    assert path(template, taken_at=WHEN) == expected


def test_name_and_ext() -> None:
    assert path("{name}{ext}", "Holiday.Photo.JPEG") == "Holiday.Photo.jpeg"
    assert path("{name}{ext}", "README") == "README"
    assert path("{name}{ext}", ".hidden") == ".hidden"
    assert path("{name}{ext:upper}", "a.Jpg") == "a.JPG"
    assert path("{name:lower}{ext}", "ÉTÉ.JPG") == "été.jpg"
    assert path("{name:upper}{ext}", "été.jpg") == "ÉTÉ.jpg"
    assert split_name("archive.tar.gz") == ("archive.tar", ".gz")
    assert split_name(".bashrc") == (".bashrc", "")


@pytest.mark.parametrize(
    ("media_type", "expected"),
    [
        (MediaType.IMAGE, "image"),
        (MediaType.VIDEO, "video"),
        (MediaType.AUDIO, "audio"),
        (None, "other"),
    ],
)
def test_type(media_type: MediaType | None, expected: str) -> None:
    assert path("{type}/{name}{ext}", media_type=media_type) == f"{expected}/IMG_0001.jpg"


def test_make_model_camera_root() -> None:
    facts = {"make": "Canon\x00\x00", "model": " Canon EOS R5 ", "root": "Phone"}
    assert path("{root}/{make}/{model}/{camera}{ext}", **facts) == (
        "Phone/Canon/Canon EOS R5/Canon EOS R5.jpg"
    )


@pytest.mark.parametrize(
    ("make", "model", "expected"),
    [
        ("Canon", "Canon EOS R5", "Canon EOS R5"),
        ("NIKON CORPORATION", "NIKON D750", "NIKON D750"),
        ("Apple", "iPhone 12", "Apple iPhone 12"),
        ("samsung", "SAMSUNG SM-G960F", "SAMSUNG SM-G960F"),
        ("Apple", None, "Apple"),
        (None, "iPhone 12", "iPhone 12"),
        ("  ", None, ""),
        (None, None, ""),
    ],
)
def test_camera_does_not_repeat_the_make(
    make: str | None, model: str | None, expected: str
) -> None:
    assert camera_name(make, model) == expected


def test_missing_text_becomes_unknown() -> None:
    rendered = render("{camera}/{root}/{name}{ext}")
    assert rendered.path().as_posix() == "Unknown/Unknown/IMG_0001.jpg"
    assert [c.where for c in rendered.changes if c.kind is ChangeKind.EMPTY] == [
        "folder 1",
        "folder 2",
    ]
    custom = Template.parse("{camera}/{name}{ext}", unknown="No camera")
    assert custom.render(FileFacts("a.jpg")).path().as_posix() == "No camera/a.jpg"
    assert path("{camera}{ext}") == "Unknown.jpg"


def test_literal_braces() -> None:
    assert path("{{{year}}}/x{{y}}{ext}", taken_at=WHEN) == "{2024}/x{y}.jpg"


def test_backslash_separates_folders_too() -> None:
    assert path("{year}\\{month:02}\\{name}{ext}", taken_at=WHEN) == "2024/03/IMG_0001.jpg"


# --- no date ------------------------------------------------------------------------


def test_no_date_goes_to_the_unknown_date_folder() -> None:
    rendered = render(DEFAULT_TEMPLATE)
    assert rendered.path().as_posix() == "Unknown date/IMG_0001.jpg"
    assert ChangeKind.NO_DATE in kinds(rendered)


def test_no_date_keeps_the_folders_without_dates() -> None:
    template = "{root}/{year}/{type}/{month:02}/{name}{ext}"
    assert path(template, root="Phone") == "Phone/Unknown date/other/IMG_0001.jpg"
    assert path(template, root="Phone", taken_at=WHEN) == "Phone/2024/other/03/IMG_0001.jpg"


def test_no_date_in_the_file_name_only() -> None:
    template = "{type}/{year}-{month:02} {name}{ext}"
    assert path(template, media_type=MediaType.VIDEO) == "video/Unknown date/IMG_0001.jpg"


def test_no_date_keeps_the_counter() -> None:
    assert path("{year}/{year}_{counter:03}{ext}") == "Unknown date/IMG_0001001.jpg"


def test_no_date_folder_is_configurable() -> None:
    template = Template.parse(DEFAULT_TEMPLATE, unknown_date="بدون تاريخ")
    assert template.render(FileFacts("a.jpg")).path().as_posix() == "بدون تاريخ/a.jpg"


def test_template_without_dates_ignores_a_missing_date() -> None:
    rendered = render("{type}/{name}{ext}")
    assert rendered.path().as_posix() == "other/IMG_0001.jpg"
    assert rendered.changes == ()


# --- refusals -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("template", "message"),
    [
        ("", "empty"),
        ("{foo}{ext}", "Unknown field '{foo}' at position 1"),
        ("{Year}{ext}", "Unknown field '{Year}'"),
        ("{ year}{ext}", "Unknown field '{ year}'"),
        ("{}{ext}", "Empty field"),
        ("{name.__class__}{ext}", "Unknown field"),
        ("{name[0]}{ext}", "Unknown field"),
        ("{year:2}{ext}", "zero-padded width"),
        ("{year:d}{ext}", "zero-padded width"),
        ("{year:}{ext}", "zero-padded width"),
        ("{month:00}{ext}", "zero-padded width"),
        ("{counter:x}{ext}", "zero-padded width"),
        ("{name:title}{ext}", "':lower' or ':upper'"),
        ("{name:02}{ext}", "':lower' or ':upper'"),
        ("{name:!r}{ext}", "':lower' or ':upper'"),
        ("{year{ext}", "position 1 is not closed"),
        ("{year", "not closed"),
        ("a}{ext}", "'}' at position 2 has no opening"),
        ("/photos/{ext}", "starts with a separator"),
        ("\\photos\\{ext}", "starts with a separator"),
        ("C:/photos/{ext}", "':'"),
        ("a//{name}{ext}", "empty folder name"),
        ("{year}/", "ends with a separator"),
        ("{name}", "must end with {ext}"),
        ("{name}{ext}{counter}", "must end with {ext}"),
        ("{name}{ext}.bak", "must end with {ext}"),
        ("../{name}{ext}", "cannot be '..'"),
        ("./{name}{ext}", "cannot be '.'"),
        ("a/../{name}{ext}", "cannot be '..'"),
        ("CON/{name}{ext}", "reserved by Windows"),
        ("lpt1.d/{name}{ext}", "reserved by Windows"),
        ("Photos./{name}{ext}", "ends with a dot or a space"),
        ("Photos /{name}{ext}", "ends with a dot or a space"),
        ("{year} ./{name}{ext}", "would end with a dot or a space"),
        (f"{'a' * 256}/{{name}}{{ext}}", "longer than 255"),
        ("{hour}:{minute}{ext}", "contains ':'"),
        ("why?/{name}{ext}", "contains '?'"),
        ("a\tb/{name}{ext}", "contains '\\t'"),
        ("{counter}/{name}{ext}", "belongs in the file name"),
        ("{name}{counter}-{counter}{ext}", "only once"),
    ],
)
def test_bad_templates_are_refused_when_parsed(template: str, message: str) -> None:
    with pytest.raises(TemplateError, match=None) as raised:
        Template.parse(template)
    assert message in str(raised.value)
    assert isinstance(raised.value, ConfigError)


@pytest.mark.parametrize(
    ("option", "value", "message"),
    [
        ("unknown_date", "", "cannot be empty"),
        ("unknown_date", "a/b", "one name"),
        ("unknown_date", "..", "cannot be '..'"),
        ("unknown_date", "No date.", "ends with a dot"),
        ("unknown_date", "nul", "reserved"),
        ("unknown", "?", "contains '?'"),
        ("unknown", "x" * 300, "longer than 255"),
    ],
)
def test_bad_folder_options_are_refused(option: str, value: str, message: str) -> None:
    with pytest.raises(TemplateError) as raised:
        Template.parse(DEFAULT_TEMPLATE, **{option: value})
    assert message in str(raised.value)


def test_parse_reports_the_fields_it_uses() -> None:
    template = Template.parse("{year}/{camera}/{name}_{counter:02}{ext}")
    assert template.fields == {"year", "camera", "name", "counter", "ext"}
    assert template.uses_date
    assert template.counter is not None
    assert not Template.parse("{name}{ext}").uses_date


# --- safe names ---------------------------------------------------------------------


def test_value_never_adds_a_folder() -> None:
    rendered = render("{model}/{name}{ext}", "a/b\\c.jpg", model="EOS 5D/Mark IV")
    assert rendered.path().parts == ("EOS 5D_Mark IV", "a_b_c.jpg")
    replaced = {c.where: c for c in rendered.changes if c.kind is ChangeKind.REPLACED}
    assert replaced["model"].before == "EOS 5D/Mark IV"
    assert replaced["model"].after == "EOS 5D_Mark IV"
    assert "name" in replaced


def test_windows_characters_and_controls_are_replaced() -> None:
    assert path("{name}{ext}", 'a<b>c:d"e|f?g*h\x00i\x1fj\x7fk.jpg') == "a_b_c_d_e_f_g_h_i_j_k.jpg"
    assert path("{name}{ext}", "lone\udc80surrogate.jpg") == "lone_surrogate.jpg"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("CON.jpg", "_CON.jpg"),
        ("con", "_con"),
        ("Nul.tar.gz", "_Nul.tar.gz"),
        ("aux .jpg", "_aux .jpg"),
        ("COM1.png", "_COM1.png"),
        ("lpt9.mp4", "_lpt9.mp4"),
        ("COM¹.jpg", "_COM¹.jpg"),
        ("CONOUT$.jpg", "_CONOUT$.jpg"),
        ("CONSOLE.jpg", "CONSOLE.jpg"),
        ("COM10.jpg", "COM10.jpg"),
    ],
)
def test_reserved_names(name: str, expected: str) -> None:
    rendered = render("{name}{ext}", name)
    assert rendered.path().as_posix() == expected
    assert (ChangeKind.RESERVED in kinds(rendered)) == (expected != name)


def test_reserved_folder_from_a_value() -> None:
    assert path("{model}/{name}{ext}", model="PRN") == "_PRN/IMG_0001.jpg"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("photo. .jpg", "photo. .jpg"),
        ("photo.", "photo"),
        ("photo . ", "photo"),
        ("..", "Unknown"),
        (".", "Unknown"),
        (" ", "Unknown"),
        ("", "Unknown"),
    ],
)
def test_trailing_dots_spaces_and_empty_names(name: str, expected: str) -> None:
    assert path("{name}{ext}", name) == expected


def test_dot_values_never_become_dot_folders() -> None:
    assert (
        path("{model}/{make}/{name}{ext}", make=".", model="..") == "Unknown/Unknown/IMG_0001.jpg"
    )


def test_trimmed_names_are_numbered_like_the_trimmed_name() -> None:
    rendered = render("{name}{ext}", "photo.")
    assert rendered.file_name(2)[0] == "photo (2)"


def test_unicode_is_composed() -> None:
    decomposed = unicodedata.normalize("NFD", "été")
    rendered = render("{model}/{name}{ext}", decomposed + ".jpg", model=decomposed)
    assert rendered.path().as_posix() == "été/été.jpg"
    assert {c.where for c in rendered.changes if c.kind is ChangeKind.NORMALIZED} == {
        "name",
        "model",
    }


def test_composition_across_the_join() -> None:
    rendered = render("{make}{model}/{name}{ext}", make="e", model="\u0301")
    assert rendered.folders == ("é",)


def test_arabic_and_emoji_are_kept() -> None:
    assert path("{root}/{name}{ext}", "صورة 😀.JPG", root="هاتف") == "هاتف/صورة 😀.jpg"


def test_long_names_are_shortened_keeping_the_extension() -> None:
    rendered = render("{name}{ext}", "ص" * 300 + ".JPG")
    name = rendered.path().name
    assert name.endswith(".jpg")
    assert len(name.encode("utf-8")) <= NAME_LIMIT
    assert name == "ص" * 125 + ".jpg"
    assert ChangeKind.SHORTENED in kinds(rendered)
    numbered = rendered.file_name(12)[0]
    assert numbered.endswith(" (12).jpg")
    assert len(numbered.encode("utf-8")) <= NAME_LIMIT


def test_shortening_never_splits_a_character() -> None:
    family = "👨‍👩‍👧"
    name = render("{name}{ext}", family * 40 + ".jpg").path().name
    assert name.endswith(family + ".jpg")
    accents = render("{name}{ext}", "e\u0301\u0302" * 200 + ".jpg").path().name
    assert unicodedata.is_normalized("NFC", accents)
    assert accents.removesuffix(".jpg").endswith("\u0302")
    assert len(accents.encode("utf-8")) <= NAME_LIMIT


def test_very_long_extension_is_shortened_too() -> None:
    name = render("{name}{ext}", "a." + "b" * 400).path().name
    assert name.startswith("a")
    assert len(name) <= NAME_LIMIT


def test_change_descriptions() -> None:
    rendered = render("{model}/{name}{ext}", model="a:b")
    (change,) = rendered.changes
    assert change.describe() == ("model: characters not allowed in names replaced ('a:b' -> 'a_b')")


def test_safe_name() -> None:
    assert safe_name("CON.JPG")[0] == "_CON.JPG"
    name, changes = safe_name("x" * 300 + ".Mp4")
    assert name.endswith(".Mp4")
    assert [c.kind for c in changes] == [ChangeKind.SHORTENED]


# --- collisions ---------------------------------------------------------------------


def place_all(
    template: str, names: list[str], planner: NamePlanner | None = None, **facts: Any
) -> list[str]:
    parsed = Template.parse(template)
    planner = planner or NamePlanner()
    return [planner.place(parsed.render(FileFacts(n, **facts))).path.as_posix() for n in names]


def test_same_name_is_numbered() -> None:
    assert place_all("{name}{ext}", ["a.jpg", "a.jpg", "a.jpg"]) == [
        "a.jpg",
        "a (2).jpg",
        "a (3).jpg",
    ]


def test_collisions_ignore_case_and_normalization() -> None:
    nfd = unicodedata.normalize("NFD", "É.jpg")
    assert place_all("{name}{ext}", ["IMG.jpg", "img.JPG", "é.jpg", nfd]) == [
        "IMG.jpg",
        "img (2).jpg",
        "é.jpg",
        "É (2).jpg",
    ]
    assert name_key("ÉTÉ.JPG") == name_key(unicodedata.normalize("NFD", "été.jpg"))


def test_counter_numbers_from_one() -> None:
    names = place_all("{year}_{counter:03}{ext}", ["a.jpg", "b.jpg", "c.jpg"], taken_at=WHEN)
    assert names == ["2024_001.jpg", "2024_002.jpg", "2024_003.jpg"]


def test_names_on_disk_are_taken() -> None:
    listing = {
        (): Listing(folders=["2024"]),
        ("2024",): Listing(files=["A.JPG", "a (2).jpg"]),
    }
    planner = NamePlanner(lambda folder: listing[folder.parts])
    assert place_all("{year}/{name}{ext}", ["a.jpg"], planner, taken_at=WHEN) == ["2024/a (3).jpg"]


def test_counter_skips_numbers_on_disk() -> None:
    planner = NamePlanner(lambda folder: Listing(files=["x_001.jpg"]))
    assert place_all("x_{counter:03}{ext}", ["a.jpg", "b.jpg"], planner) == [
        "x_002.jpg",
        "x_003.jpg",
    ]


def test_thousands_of_files_with_one_name_are_numbered_quickly() -> None:
    """Each goes on from the number of the one before instead of trying all of them."""
    names = place_all("{year}{ext}", ["a.jpg", "b.JPG", "c.png"] * 1000, taken_at=WHEN)
    assert names[:4] == ["2024.jpg", "2024 (2).jpg", "2024.png", "2024 (3).jpg"]
    assert names[-1] == "2024 (1000).png" and names[-2] == "2024 (2000).jpg"
    assert len(set(names)) == 3000


def test_a_file_with_a_low_number_keeps_it_after_others_were_numbered() -> None:
    """The numbers already given are skipped, but not the one that is the file's own."""
    planner = NamePlanner(lambda folder: Listing(files=["a (2).jpg", "a (3).jpg"]))
    rendered = Template.parse("{name}{ext}").render(FileFacts("a.jpg"))
    others = [planner.place(rendered).path.name for _ in range(3)]
    assert others == ["a.jpg", "a (4).jpg", "a (5).jpg"]
    own = planner.place(rendered, current=PurePosixPath("a (3).jpg"))
    assert (own.path.name, own.in_place) == ("a (3).jpg", True)
    elsewhere = planner.place(rendered, current=PurePosixPath("x/a (2).jpg"))
    assert elsewhere.path.name == "a (6).jpg"


def test_a_file_already_in_place_is_not_a_collision() -> None:
    planner = NamePlanner(lambda folder: Listing(files=["a.jpg", "a (2).jpg"]))
    rendered = Template.parse("{name}{ext}").render(FileFacts("a.jpg"))
    second = planner.place(rendered, current=PurePosixPath("a (2).jpg"))
    first = planner.place(rendered, current=PurePosixPath("a.jpg"))
    newcomer = planner.place(rendered)
    assert (second.path.name, second.in_place, second.number) == ("a (2).jpg", True, 2)
    assert (first.path.name, first.in_place, first.number) == ("a.jpg", True, 1)
    assert (newcomer.path.name, newcomer.in_place) == ("a (3).jpg", False)


def test_a_case_change_of_the_file_itself_is_not_a_collision() -> None:
    planner = NamePlanner(lambda folder: Listing(files=["IMG.JPG"]))
    rendered = Template.parse("{name}{ext}").render(FileFacts("IMG.JPG"))
    placed = planner.place(rendered, current=PurePosixPath("IMG.JPG"))
    assert (placed.path.as_posix(), placed.in_place, placed.number) == ("IMG.jpg", False, 1)
    assert planner.place(rendered).path.as_posix() == "IMG (2).jpg"


def test_an_existing_folder_keeps_its_spelling() -> None:
    listing = {(): Listing(folders=["canon"]), ("canon",): Listing()}
    planner = NamePlanner(lambda folder: listing[folder.parts])
    rendered = Template.parse("{make}/{name}{ext}").render(FileFacts("a.jpg", make="Canon"))
    placed = planner.place(rendered)
    assert placed.path.as_posix() == "canon/a.jpg"
    assert [c.kind for c in placed.changes] == [ChangeKind.EXISTING]


def test_planned_folders_are_shared_whatever_their_case() -> None:
    template = Template.parse("{make}/{name}{ext}")
    planner = NamePlanner()
    first = planner.place(template.render(FileFacts("a.jpg", make="Canon")))
    second = planner.place(template.render(FileFacts("a.jpg", make="CANON")))
    assert first.path.as_posix() == "Canon/a.jpg"
    assert second.path.as_posix() == "Canon/a (2).jpg"


def test_a_folder_does_not_take_the_name_of_a_file() -> None:
    planner = NamePlanner(lambda folder: Listing(files=["2024"]) if not folder.parts else Listing())
    placed = place_all("{year}/{name}{ext}", ["a.jpg"], planner, taken_at=WHEN)
    assert placed == ["2024 (2)/a.jpg"]
    file_first = NamePlanner()
    assert place_all("{name}{ext}", ["x"], file_first) == ["x"]
    assert place_all("{make}/{name}{ext}", ["a.jpg"], file_first, make="X") == ["X (2)/a.jpg"]


def test_listing_is_read_once_per_existing_folder_only() -> None:
    calls: list[tuple[str, ...]] = []

    def listing(folder: PurePosixPath) -> Listing:
        calls.append(folder.parts)
        return Listing(folders=["2024"]) if not folder.parts else Listing()

    planner = NamePlanner(listing)
    place_all("{year}/{month:02}/{name}{ext}", ["a.jpg", "b.jpg", "a.jpg"], planner, taken_at=WHEN)
    assert calls == [(), ("2024",)]


def test_same_order_gives_the_same_names() -> None:
    names = ["a.jpg", "A.jpg", "b.jpg", "a.JPG", "B.jpeg"]
    assert place_all("{name}{ext}", names) == place_all("{name}{ext}", names)


def test_numbered_change_is_reported() -> None:
    planner = NamePlanner()
    rendered = Template.parse("{name}{ext}").render(FileFacts("a.jpg"))
    planner.place(rendered)
    placed = planner.place(rendered)
    (change,) = placed.changes
    assert (change.kind, change.before, change.after) == (
        ChangeKind.NUMBERED,
        "a.jpg",
        "a (2).jpg",
    )
