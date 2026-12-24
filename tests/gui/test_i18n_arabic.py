"""The Arabic catalogue against the window's source, the bidi helpers and choosing a language.

No window is made here: these run in a few milliseconds.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest

from mediasift.actions import executor, importing, move, retag, undo
from mediasift.api import ATTENTION, DONE, FAILED, SKIPPED
from mediasift.cli.gui import LANGUAGES as CLI_LANGUAGES
from mediasift.gui import i18n
from mediasift.gui.i18n import ar, ar_reasons
from mediasift.gui.i18n.bidi import FSI, LRI, PDI, RLM
from mediasift.gui.jobs import stage_title
from mediasift.gui.review import result_state_title
from mediasift.hashing import audio_fp
from mediasift.hashing import images as image_hashing
from mediasift.hashing import video as video_hashing
from mediasift.keeper import image_rules, video_rules
from mediasift.match import (
    audio,
    bursts,
    clips,
    decisions,
    exact,
    similar,
    sounds,
    tag_hints,
    voice,
)
from mediasift.match import video as video_matching
from mediasift.organize import importing as import_plan
from mediasift.organize import metadata, music, plan
from mediasift.scan import scanner
from tests.gui.rtl_support import gui_tr_calls, latin_left, placeholders, tr_calls

ARABIC_LETTER = re.compile(r"[؀-ۿ]")
# Texts that read the same in Arabic: symbols, the product's name, a label and its value.
SAME_IN_ARABIC = {
    "−",
    "+",
    "100%",
    "MediaSift — {folder}",
    "{subject}: {detail}",
    "{width} × {height}",
}
# Names of formats and standards, which have no Arabic form.
FORMATS = re.compile(r"\b(?:JPEG|EXIF|HDR)\b")
CATALOG = {**ar.CATALOG, **ar_reasons.CATALOG}


@pytest.fixture
def arabic() -> Iterator[None]:
    i18n.set_language(i18n.ARABIC)
    yield
    i18n.set_language(i18n.ENGLISH)


def test_every_text_of_the_window_has_an_arabic_entry() -> None:
    texts, problems = gui_tr_calls()
    assert not problems
    assert len(texts) > 200  # the scan found the window's texts, not an empty folder
    missing = sorted(texts - set(CATALOG))
    assert not missing, f"no Arabic for: {missing}"
    unused = sorted(set(CATALOG) - texts)
    assert not unused, f"Arabic for texts the window no longer has: {unused}"


def test_every_arabic_entry_keeps_the_placeholders_of_its_english_text() -> None:
    wrong = {
        english: arabic
        for english, arabic in CATALOG.items()
        if placeholders(english) != placeholders(arabic)
    }
    assert not wrong


def test_the_scan_refuses_a_text_it_cannot_read() -> None:
    source = 'tr("Scan")\nname = "x"\ntr(name)\ni18n.tr(f"{name}")\nself.tr("a" + name)\n'
    texts, problems = tr_calls(source)
    assert texts == ["Scan"]
    assert [p.split(": ", 1)[0] for p in problems] == ["<source>:3", "<source>:4", "<source>:5"]


def test_arabic_entries_are_arabic() -> None:
    assert not set(ar.CATALOG) & set(ar_reasons.CATALOG), "one text, one place"
    for english, arabic in CATALOG.items():
        if english in SAME_IN_ARABIC:
            assert i18n.strip_isolates(arabic) == english
            continue
        assert ARABIC_LETTER.search(arabic), english
        without_fields = FORMATS.sub(" ", re.sub(r"\{\w+\}", " ", arabic))
        assert not latin_left(without_fields), (english, arabic)
        assert not re.search(r"[٠-٩۰-۹]", arabic), "Western digits only"


def test_key_names_are_isolated_in_arabic() -> None:
    hint = ar.CATALOG[next(text for text in ar.CATALOG if text.startswith("Keys: "))]
    for name in ("K", "Shift+K", "R", "U", "J", "F", "Ctrl+Z", "Ctrl+Y"):
        assert f"{FSI}{name}{PDI}" in hint, name
    assert f"{FSI}Ctrl+Z{PDI}" in ar.CATALOG["Take back the last decision (Ctrl+Z)"]


def test_isolate_wraps_a_value_in_first_strong_isolate() -> None:
    assert i18n.isolate("/home/sara/a.jpg") == "\u2068/home/sara/a.jpg\u2069"
    assert i18n.isolate(42) == "\u206842\u2069"
    assert i18n.isolate_left_to_right("4 × 3") == "\u20664 × 3\u2069" == f"{LRI}4 × 3{PDI}"
    assert i18n.strip_isolates(i18n.isolate(i18n.isolate_left_to_right("x"))) == "x"
    assert i18n.strip_isolates(i18n.isolate_right_to_left_line("x")) == "x"


def test_english_text_is_left_as_it_is() -> None:
    path = "/home/sara/a.jpg"
    assert i18n.tr("Library folder: {path}", path=path) == f"Library folder: {path}"
    assert i18n.isolate_in_rtl(path) == path


@pytest.mark.usefixtures("arabic")
def test_values_in_an_arabic_sentence_are_isolated() -> None:
    path = "/home/sara/2024/a.jpg"
    assert i18n.tr("Library folder: {path}", path=path) == f"مجلد المكتبة: {FSI}{path}{PDI}"
    assert i18n.tr("{count} {count:file|files}, {size}", count=3, size="1.5 MiB") == (
        f"عدد الملفات: {FSI}3{PDI}، الحجم: {FSI}1.5 MiB{PDI}"
    )
    assert i18n.isolate_in_rtl(path) == f"{RLM}{FSI}{path}{PDI}"
    # Dimensions read left to right as a whole, width first.
    assert i18n.tr("{width} × {height}", width=4000, height=3000) == (
        f"{LRI}{FSI}4000{PDI} × {FSI}3000{PDI}{PDI}"
    )


@pytest.mark.parametrize(
    ("locale", "expected"),
    [("ar_EG", "ar"), ("ar-SA", "ar"), ("AR", "ar"), ("en_GB", "en"), ("fr-FR", "en"), ("", "en")],
)
def test_a_locale_picks_its_language_or_english(locale: str, expected: str) -> None:
    assert i18n.match_language(locale) == expected


def test_languages_offered_by_name() -> None:
    assert i18n.languages() == (i18n.ENGLISH, i18n.ARABIC)
    assert i18n.language_name("ar") == "العربية" and i18n.language_name("en") == "English"
    assert i18n.is_right_to_left("ar") and not i18n.is_right_to_left("en")


def test_the_command_line_offers_the_window_languages() -> None:
    assert sorted(CLI_LANGUAGES) == sorted(i18n.languages())


STAGES = [
    scanner.STAGE,
    exact.STAGE_PARTIAL,
    exact.STAGE_FULL,
    exact.STAGE_CHECK,
    exact.STAGE_GROUPS,
    similar.STAGE_LOAD,
    similar.STAGE_COMPARE,
    similar.STAGE_GROUPS,
    image_hashing.STAGE_IMAGES,
    image_rules.STAGE_QUALITY,
    video_rules.STAGE_DETAIL,
    bursts.STAGE_BURSTS,
    decisions.STAGE,
    executor.STAGE,
    undo.STAGE,
    video_hashing.STAGE_VIDEOS,
    video_hashing.STAGE_LOAD,
    audio_fp.STAGE_AUDIO,
    video_matching.STAGE_PICTURES,
    video_matching.STAGE_SOUND,
    video_matching.STAGE_GROUPS,
    clips.STAGE_CLIPS,
    clips.STAGE_GROUPS,
    metadata.STAGE_METADATA,
    sounds.STAGE_INDEX,
    sounds.STAGE_COMPARE,
    audio.STAGE_GROUPS,
    voice.STAGE_GROUPS,
    tag_hints.STAGE_TAG_HINTS,
    music.STAGE_REPORT,
    music.STAGE_PROPOSE,
    retag.STAGE,
    plan.STAGE,
    move.STAGE,
    importing.STAGE,
    import_plan.STAGE_LOOK,
    import_plan.STAGE_COMPARE,
]


@pytest.mark.usefixtures("arabic")
@pytest.mark.parametrize("stage", STAGES)
def test_every_stage_of_a_job_has_an_arabic_name(stage: str) -> None:
    title = stage_title(stage)
    assert ARABIC_LETTER.search(title) and not latin_left(title)


@pytest.mark.usefixtures("arabic")
def test_what_happened_to_a_file_is_said_in_arabic() -> None:
    for state in (DONE, SKIPPED, FAILED, ATTENTION):
        assert ARABIC_LETTER.search(result_state_title(state)), state
