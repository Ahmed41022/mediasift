"""Every reason the library can give is said in Arabic, whatever files and folders are called."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import pytest
from hypothesis import given
from hypothesis import strategies as st

import mediasift
from mediasift.api import MemberInfo
from mediasift.core.types import MatchKind
from mediasift.gui import i18n, reasons
from mediasift.gui.i18n import ar_reasons, strip_isolates
from mediasift.gui.i18n.bidi import FSI, PDI
from mediasift.gui.reasons import member_reason, reason_text, unknown_parts
from mediasift.keeper import built_in_engine
from mediasift.keeper.image_rules import LesserCopyRule
from mediasift.keeper.ruleset import RULE_TEXTS
from tests.gui.reason_samples import (
    SOURCES,
    Said,
    decision_reasons,
    lesser_copies,
    rule_reasons,
    source_fragments,
)
from tests.gui.rtl_support import latin_left

MOTION = "motion part of the Live Photo {name}: it goes with the photo"


@pytest.fixture(scope="module")
def said() -> list[Said]:
    """Everything the real rules and decisions say about the samples."""
    return [*rule_reasons(), *decision_reasons()]


@pytest.fixture
def arabic() -> Iterator[None]:
    i18n.set_language(i18n.ARABIC)
    yield
    i18n.set_language(i18n.ENGLISH)


def templates(text: str, path: PurePosixPath | None = None) -> list[str]:
    """The wordings ``text`` was read as; what is not known stands for itself."""
    _, pieces = reasons._read(text, reasons._folders_of(path))
    return [piece if isinstance(piece, str) else piece.template for piece in pieces]


# --- nothing is forgotten ---


def test_every_reason_the_library_gives_is_known(said: list[Said]) -> None:
    left = {(s.source, part) for s in said for part in unknown_parts(s.text, s.path)}
    assert not left, f"add these wordings to gui/reasons.py and ar_reasons.py: {sorted(left)}"


@pytest.mark.parametrize("source", SOURCES, ids=lambda path: path.name)
def test_the_samples_make_the_library_say_all_it_can(said: list[Said], source: Path) -> None:
    """A new sentence in a rule or a decision fails here until a sample brings it about."""
    everything = "\n".join({s.text for s in said})
    fragments = source_fragments(source.read_text(encoding="utf-8"))
    assert fragments, "nothing was read from the source"
    missing = sorted(text for text in fragments if text not in everything)
    assert not missing, f"no sample in reason_samples.py brings these about: {missing}"


def test_every_rule_of_every_kind_speaks_in_the_samples(said: list[Said]) -> None:
    engines = [built_in_engine(kind) for kind in MatchKind]
    names = {rule.name for engine in engines for rule in engine.hard}
    names |= {rule.name for engine in engines for rule, _ in engine.rules}
    assert not names - {s.source for s in said}


@pytest.mark.parametrize(
    ("copy", "expected"),
    [
        ("resized", ["higher resolution ({size})", "more complete metadata ({facts})"]),
        ("blurred", ["sharper"]),
        ("recompressed", ["less compressed (JPEG quality about {quality})"]),
        ("stripped", ["more complete metadata ({facts})"]),
        ("enlarged", ["more real detail at the same size", "sharper"]),
    ],
)
def test_the_joined_reason_of_a_lesser_copy_is_taken_apart(copy: str, expected: list[str]) -> None:
    group = lesser_copies()[copy]
    original, lesser = LesserCopyRule().score_group(group)
    assert original.value > lesser.value
    assert templates(original.reason) == expected
    kept = built_in_engine(MatchKind.SIMILAR_IMAGE).choose(group)
    assert kept.keeper_id == group[0].id
    assert templates(kept.reason)[: len(expected)] == expected


def test_a_sentence_in_the_source_is_found() -> None:
    source = (
        "class New(Rule):\n"
        '    """It says something."""\n'
        "    def score(self, one, group):\n"
        '        """Not this."""\n'
        '        extra = one.extra["not this either"]\n'
        '        return RuleScore(1.0, f"newer ({extra:.0f} days old)" if extra else "fresh")\n'
    )
    assert source_fragments(source) == {"newer (", " days old)", "fresh"}


def test_no_wording_is_left_that_the_library_no_longer_uses(said: list[Said]) -> None:
    used = {name for s in said for name in templates(s.text, PurePosixPath(s.path.as_posix()))}
    tables = (*reasons._SENTENCES, *reasons._FOLDERS, *reasons._PARTS)
    plan = Path(mediasift.__file__).parent / "actions" / "plan.py"
    assert "motion part of the Live Photo {" in plan.read_text(encoding="utf-8")
    assert {wording.template for wording in tables} - used == {MOTION}


def test_every_rule_has_an_arabic_title() -> None:
    assert set(ar_reasons.RULE_TITLES) == set(RULE_TEXTS)
    for code, title in ar_reasons.RULE_TITLES.items():
        assert re.search(r"[؀-ۿ]", title), code
        assert latin_left(title) in ("", "JPEG", "HDR"), code


# --- the texts ---


@pytest.mark.usefixtures("arabic")
def test_no_english_is_left_in_an_arabic_reason(said: list[Said]) -> None:
    """Only what the library filled in: names, sizes, formats, each isolated in one piece."""
    for s in said:
        text = reason_text(s.text, s.path)
        around = re.sub(r"JPEG|EXIF|HDR", "", text)
        while (less := re.sub(f"{FSI}[^{FSI}{PDI}]*{PDI}", "", around)) != around:
            around = less
        assert not latin_left(around), (s.text, text)
        assert strip_isolates(text) != s.text


def test_in_english_a_reason_is_as_the_library_wrote_it(said: list[Said]) -> None:
    assert all(reason_text(s.text, s.path) == s.text for s in said)
    assert i18n.rule_title("sharpness", "Sharpness") == "Sharpness"


@pytest.mark.usefixtures("arabic")
def test_a_reason_reads_as_arabic() -> None:
    text = reason_text("kept: higher resolution (4000×3000), more complete metadata (date, camera)")
    assert text == (
        f"أُبقي عليه: دقة أعلى ({FSI}4000×3000{PDI})، "
        f"بيانات أكمل عن التصوير ({FSI}التاريخ، الكاميرا{PDI})"
    )
    assert reason_text("duplicate of IMG_1 (2).jpg") == f"نسخة من {FSI}IMG_1 (2).jpg{PDI}"
    assert strip_isolates(reason_text("not available (missing)")) == "غير متاح (مفقود)"
    assert reason_text("") == ""
    assert i18n.rule_title("sharpness", "Sharpness") == ar_reasons.RULE_TITLES["sharpness"]
    assert i18n.rule_title("from_a_plugin", "My rule") == "My rule"


# --- names that look like something else ---


@pytest.mark.parametrize(
    ("text", "template", "name"),
    [
        ("duplicate of kept: a, sharper.jpg", "duplicate of {name}", "kept: a, sharper.jpg"),
        (
            "another name of x (hard link): removing it frees nothing (hard link): "
            "removing it frees nothing",
            "another name of {name} (hard link): removing it frees nothing",
            "x (hard link): removing it frees nothing",
        ),
        ("a part of a, 0:01–0:02, 1:12–1:27", "a part of {name}, {range}", "a, 0:01–0:02"),
        ("a part of a, b.mp4", "a part of {name}", "a, b.mp4"),
        (
            "burst: b looks best, the rest is up to you looks best, the rest is up to you",
            "burst: {name} looks best, the rest is up to you",
            "b looks best, the rest is up to you",
        ),
        ("original of missing", "original of {name}", "missing"),
    ],
)
@pytest.mark.usefixtures("arabic")
def test_a_file_may_be_called_anything(text: str, template: str, name: str) -> None:
    assert templates(text) == [template]
    assert f"{FSI}{name}{PDI}" in reason_text(text)


def test_a_folder_with_commas_is_one_folder_where_nothing_else_makes_sense() -> None:
    known = ["in {folder}", "shorter path"]
    assert templates("kept: in Cairo, 2019 (old), trip, shorter path") == known
    assert templates("kept: in WhatsApp, old, a folder of copies, sharper") == [
        "in {folder}, a folder of copies",
        "sharper",
    ]


@pytest.mark.usefixtures("arabic")
def test_the_path_tells_a_folder_from_a_reason() -> None:
    text = "kept: in Camera, sharper"
    assert templates(text) == ["in {folder}", "sharper"]
    assert templates(text, PurePosixPath("/m/Camera/a.jpg")) == ["in {folder}", "sharper"]
    odd = PurePosixPath("/m/Camera, sharper/a.jpg")
    assert templates(text, odd) == ["in {folder}"]
    assert f"{FSI}Camera, sharper{PDI}" in reason_text(text, odd)
    # A path that does not help (the file was moved since) does no harm.
    assert templates(text, PurePosixPath("/elsewhere/a.jpg")) == ["in {folder}", "sharper"]


WORDS = ("Camera", "sharper", "in", "a folder of copies", "2019", "(old)", "shorter path", "kept: ")
FOLDER = st.lists(st.sampled_from(WORDS), min_size=1, max_size=5).map(", ".join)
PARTS = {
    "higher resolution (4000×3000)": "higher resolution ({size})",
    "more complete metadata (date, camera)": "more complete metadata ({facts})",
    "sharper": "sharper",
    "lossless (FLAC), though its sound ends at 16 kHz": (
        "lossless ({codec}), though its sound ends at {frequency}"
    ),
    "has tags, though their text is damaged": "has tags, though their text is damaged",
    "taken earlier (2021-05-01 12:00)": "taken earlier ({time})",
}


@given(
    FOLDER,
    st.sampled_from(("in {folder}", "in preferred folder {folder}")),
    st.permutations(sorted(PARTS)),
    st.integers(0, 2),
)
def test_a_reason_is_taken_apart_as_it_was_put_together(
    folder: str, wording: str, others: list[str], before: int
) -> None:
    parts = [*others[:before], wording.format(folder=folder), *others[before : before + 2]]
    expected = [PARTS.get(part, wording) for part in parts]
    path = PurePosixPath("/library") / folder / "a.jpg"
    assert templates("kept: " + ", ".join(parts), path) == expected


@pytest.mark.usefixtures("arabic")
def test_what_is_not_known_stays_as_it_is_between_the_rest() -> None:
    """A rule of an add-on, for example."""
    text = reason_text("kept: sharper, five stars, as rated (by you), shorter path")
    assert text == f"أُبقي عليه: صورة أكثر حدة، {FSI}five stars, as rated (by you){PDI}، مسار أقصر"
    assert strip_isolates(reason_text("five stars, as rated")) == "five stars, as rated"


@pytest.mark.usefixtures("arabic")
def test_what_the_user_wrote_is_not_translated() -> None:
    when = datetime(2024, 1, 1, tzinfo=UTC)
    member = MemberInfo(1, Path("a.jpg"), 10, when, "image", 1, reason="sharper", decision="keep")
    assert member_reason(member) == "صورة أكثر حدة"
    own = MemberInfo(1, Path("a.jpg"), 10, when, "image", 1, reason="sharper", decided_by="user")
    assert strip_isolates(member_reason(own)) == "sharper"


def test_a_very_long_name_takes_no_time() -> None:
    text = "kept: in " + ", ".join(["in Camera"] * 100) + ", shorter path"
    assert templates(text)[-1] == "shorter path"
