"""The draft of the Rules page and its folder names, without a window."""

from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath

import pytest

from mediasift.api import FolderInfo, RuleInfo, RuleSetInfo
from mediasift.gui.rules.draft import (
    Draft,
    Loaded,
    chosen_folder,
    folder_rows,
    shown_name,
    typed_folder,
)
from mediasift.keeper.rules import FolderPatterns

BUILT_IN = (FolderInfo("Camera", "prefer", "built-in"), FolderInfo("Cache", "avoid", "built-in"))


def loaded(*folders: FolderInfo, changed: bool = False, first: bool = False) -> Loaded:
    info = RuleSetInfo("exact", (), folders or BUILT_IN, first, True, changed)
    return Loaded(info, BUILT_IN)


@pytest.mark.parametrize(
    "folder",
    [
        r"C:\photos\Trip [2020]",
        r"C:\photos\what* is? this[",
        r"\\nas\family\Trip [2020]",
        r"D:\Holiday",
    ],
)
def test_a_chosen_windows_folder_holds_itself_and_all_below_it_and_nothing_beside(
    folder: str,
) -> None:
    patterns = FolderPatterns(chosen_folder(folder))
    chosen = PureWindowsPath(folder)

    assert patterns.match(chosen) is not None
    assert patterns.match(chosen / "a" / "b [1]") is not None
    assert patterns.match(chosen.parent / "Another") is None
    assert patterns.match(chosen.parent / (chosen.name + " 2")) is None


def test_a_chosen_linux_folder_holds_itself_and_all_below_it() -> None:
    patterns = FolderPatterns(chosen_folder("/home/sara/Trip [2020]"))

    assert patterns.match(PurePosixPath("/home/sara/Trip [2020]")) is not None
    assert patterns.match(PurePosixPath("/home/sara/Trip [2020]/x/y")) is not None
    assert patterns.match(PurePosixPath("/home/sara/Trip 2")) is None
    assert chosen_folder("/") == ()


def test_a_typed_name_keeps_its_stars_and_takes_brackets_literally() -> None:
    assert typed_folder("Camera") == ("Camera",)
    assert typed_folder(" WhatsApp* ") == ("WhatsApp*",)
    assert typed_folder("Photos\\Saved") == ("Photos/Saved", "Photos/Saved/*")
    assert typed_folder("Photos/Saved/*") == ("Photos/Saved", "Photos/Saved/*")
    assert typed_folder("  ") == typed_folder("/") == ()
    literal = FolderPatterns(typed_folder("Trip [2020]"))
    assert literal.match(PurePosixPath("/m/Trip [2020]/x")) is not None
    assert literal.match(PurePosixPath("/m/Trip 2")) is None


def test_a_folder_and_what_is_below_it_are_one_line() -> None:
    names = chosen_folder("/home/sara/Trip [2020]")
    folders = tuple(FolderInfo(name, "prefer", "rules") for name in names)

    (row,) = folder_rows(folders, "prefer")

    assert row.names == names and row.below
    assert shown_name(row.name) == "/home/sara/Trip [2020]"


def test_putting_a_folder_back_leaves_nothing_to_save() -> None:
    draft, state = Draft(), loaded()

    draft.place_folders(state, ["camera"], "avoid")
    assert draft.changes().folders == {"camera": "avoid"}
    first = draft.folders_shown(state)[0]
    assert (first.name, first.place) == ("Camera", "avoid")
    draft.place_folders(state, ["Camera"], "prefer")
    assert draft.is_empty(state.info)

    draft.place_folders(state, ["New"], "prefer")
    draft.place_folders(state, ["new"], "neutral")
    assert draft.is_empty(state.info)


def rule(level: str) -> RuleInfo:
    return RuleInfo("name", "", "", "", False, level, "normal", ("off", "low", "normal", "high"))


def test_the_built_in_rules_are_a_draft_only_when_something_was_changed() -> None:
    assert Draft(from_built_in=True).is_empty(loaded().info)
    changed = loaded(FolderInfo("Mine", "prefer", "rules"), changed=True, first=True)
    draft = Draft(from_built_in=True)

    assert not draft.is_empty(changed.info)
    assert draft.folders_shown(changed) == BUILT_IN
    assert draft.level(rule("off")) == "normal" and not draft.first(changed.info)
    draft.set_level(rule("off"), "off")
    assert draft.levels == {"name": "off"}
