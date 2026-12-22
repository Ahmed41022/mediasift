"""``rules.json``: what is written, and that no bad file or failed write ever decides anything."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
from typing import Any

import pytest

from mediasift.core.errors import ConfigError, LibraryError
from mediasift.core.types import MatchKind
from mediasift.keeper import RuleChanges, RuleStore, built_in_engine
from mediasift.keeper.ruleset import DAMAGED_FILE, FORMAT, RULES_FILE

VIDEO, SOUND, EXACT = MatchKind.SIMILAR_VIDEO, MatchKind.SIMILAR_AUDIO, MatchKind.EXACT
ARABIC = "صور العائلة ٢٠٢١"
SETS = {
    VIDEO: RuleChanges({"bitrate": "off", "name": "high"}, {ARABIC: "prefer"}, True),
    EXACT: RuleChanges(folders={"Downloads": "neutral"}),
}


@pytest.fixture
def store(tmp_path: Path) -> RuleStore:
    return RuleStore(tmp_path, built_in_engine)


def write(store: RuleStore, document: object) -> bytes:
    text = document if isinstance(document, str) else json.dumps(document, ensure_ascii=False)
    store.path.write_bytes(text.encode("utf-8"))
    return store.path.read_bytes()


def kinds(**values: Any) -> dict[str, Any]:
    return {"format": FORMAT, "kinds": values}


def test_no_file_means_the_built_in_rules_and_makes_none(store: RuleStore) -> None:
    assert store.load() == {}
    store.reset()
    store.reset(VIDEO)
    assert not store.path.exists()


def test_what_is_saved_comes_back_and_is_readable(store: RuleStore) -> None:
    store.save(SETS)
    assert store.load() == SETS
    text = store.path.read_bytes().decode("utf-8")
    assert ARABIC in text and "\r" not in text
    assert json.loads(text) == {
        "format": 1,
        "kinds": {
            "exact": {"folders": {"Downloads": "neutral"}},
            "similar_video": {
                "levels": {"bitrate": "off", "name": "high"},
                "folders": {ARABIC: "prefer"},
                "folders_first": True,
            },
        },
    }
    assert [p.name for p in store.path.parent.iterdir()] == [RULES_FILE]


def test_a_byte_order_mark_from_an_editor_is_fine(store: RuleStore) -> None:
    store.save(SETS)
    store.path.write_bytes(b"\xef\xbb\xbf" + store.path.read_bytes())
    assert store.load() == SETS


def test_normal_written_by_hand_is_no_change(store: RuleStore) -> None:
    write(store, kinds(exact={"levels": {"name": "normal"}, "folders_first": False}))
    assert store.load() == {}


def test_resetting_one_kind_leaves_the_others(store: RuleStore) -> None:
    store.save(SETS)
    store.reset(VIDEO)
    assert store.load() == {EXACT: SETS[EXACT]}
    store.reset()
    assert store.load() == {}


@pytest.mark.parametrize(
    ("document", "problem"),
    [
        ("", "Expecting value"),
        ('{"format": 1, "kinds": {"exact": {"lev', "Unterminated string"),
        ("[" * 100_000, "nested too deeply|Expecting value"),
        ("[]", "expected an object"),
        ("{}", "which format"),
        ({"format": True, "kinds": {}}, "which format"),
        ({"format": "1", "kinds": {}}, "which format"),
        ({"format": 0}, "which format"),
        ({"format": 1, "more": 1}, "'more' is not known"),
        ({"format": 1, "kinds": []}, "kinds: expected an object"),
        (kinds(nothing={}), "no kind of group 'nothing'"),
        (kinds(exact=[]), "exact: expected an object"),
        (kinds(exact={"weights": {}}), "'weights' is not known"),
        (kinds(exact={"levels": {"name": 3}}), "'name' needs a text"),
        (kinds(exact={"levels": {"name": "very"}}), "can be off, low, normal, high"),
        (kinds(exact={"levels": {"from_a_plugin": "off"}}), "has no rule 'from_a_plugin'"),
        (kinds(exact={"levels": {"read_only": "off"}}), "read_only cannot be changed"),
        (kinds(video_clip={"levels": {"duration": "off"}}), "are fixed"),
        (kinds(exact={"folders": {"a": "keep"}}), "a folder is one of"),
        (kinds(exact={"folders_first": 1}), "true or false"),
        ('{"format": 1, "kinds": {"exact": {}, "exact": {}}}', "'exact' is given twice"),
    ],
)
def test_a_file_that_cannot_be_understood_is_an_error(
    store: RuleStore, document: object, problem: str
) -> None:
    before = write(store, document)
    with pytest.raises(ConfigError, match=problem) as caught:
        store.load()
    assert RULES_FILE in str(caught.value) and "mediasift rules --reset" in str(caught.value)
    assert store.path.read_bytes() == before
    # Resetting always helps, and keeps what was there.
    store.reset()
    assert store.load() == {}
    assert store.path.with_name(DAMAGED_FILE).read_bytes() == before


def test_text_in_another_encoding_is_an_error(store: RuleStore) -> None:
    store.save(SETS)
    store.path.write_bytes(store.path.read_bytes().decode("utf-8").encode("utf-16"))
    with pytest.raises(ConfigError, match=r"rules\.json"):
        store.load()


def test_a_file_from_a_newer_version_is_refused_and_left_alone(store: RuleStore) -> None:
    before = write(store, {"format": 2, "sets": ["something new"]})
    for action in (store.load, store.reset, lambda: store.reset(VIDEO)):
        with pytest.raises(ConfigError, match="newer version of MediaSift"):
            action()
    assert store.path.read_bytes() == before
    assert [p.name for p in store.path.parent.iterdir()] == [RULES_FILE]


def test_a_kind_can_be_reset_when_only_its_own_part_is_bad(store: RuleStore) -> None:
    good = {"levels": {"lossless": "off"}}
    write(store, kinds(similar_video={"levels": {"gone": "off"}}, similar_audio=good))
    with pytest.raises(ConfigError, match="gone"):
        store.reset(SOUND)
    store.reset(VIDEO)
    assert store.load() == {SOUND: RuleChanges({"lossless": "off"})}


def _full(*_: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def _denied(*_: object) -> None:
    raise PermissionError(errno.EACCES, "Permission denied")


@pytest.mark.parametrize(("name", "failure"), [("fsync", _full), ("replace", _denied)])
def test_a_write_that_fails_leaves_the_old_file_as_it_was(
    store: RuleStore, monkeypatch: pytest.MonkeyPatch, name: str, failure: Any
) -> None:
    store.save(SETS)
    before = store.path.read_bytes()
    with monkeypatch.context() as patched:
        patched.setattr(os, name, failure)
        for action in (lambda: store.save({}), store.reset, lambda: store.reset(VIDEO)):
            with pytest.raises(LibraryError, match="The rules are as they were"):
                action()
    assert store.path.read_bytes() == before
    assert store.load() == SETS
    store.save({})  # what the failure left behind is not in the way
    assert store.load() == {}
    assert [p.name for p in store.path.parent.iterdir()] == [RULES_FILE]


def test_a_folder_that_cannot_be_written_leaves_the_old_file(store: RuleStore) -> None:
    store.save(SETS)
    before = store.path.read_bytes()
    # A folder in the way of the temporary file: refused on every system, for every user.
    store.path.with_name(RULES_FILE + ".tmp").mkdir()
    with pytest.raises(LibraryError, match="cannot write"):
        store.save({})
    assert store.path.read_bytes() == before


def test_a_file_that_cannot_be_read_is_an_error(store: RuleStore) -> None:
    store.path.mkdir()
    with pytest.raises(ConfigError, match="cannot read"):
        store.load()
