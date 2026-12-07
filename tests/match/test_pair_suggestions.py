"""Suggestions never set an original against its own edited copy."""

from __future__ import annotations

import shutil
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from mediasift.core.types import (
    Choice,
    DecisionSource,
    FileRecord,
    MatchGroup,
    MatchKind,
    MatchMember,
    Root,
)
from mediasift.db.matches import Decision, MatchesRepo
from mediasift.jobs.context import JobContext
from mediasift.keeper import default_engine
from mediasift.match.decisions import Candidate, suggest_keepers
from mediasift.match.exact import ExactMatcher
from tests.match.library import Library
from tests.media.phone import edited_pair, still_bytes


@dataclass(frozen=True)
class Picked:
    keeper_id: int
    reason: str = "picked by the test"


class PickByName:
    """A chooser that keeps the eligible file with the given name."""

    features: Mapping[str, int] = {}

    def __init__(self, name: str) -> None:
        self.name = name

    def choose(
        self,
        candidates: Sequence[Candidate],
        *,
        eligible: Collection[int] | None = None,
        against: Collection[int] | None = None,
    ) -> Picked:
        allowed = [c for c in candidates if eligible is None or c.id in eligible]
        named = [c for c in allowed if c.record.rel_path.name == self.name]
        return Picked((named or allowed)[0].id)


@pytest.fixture
def root(tmp_path: Path, lib: Library) -> Root:
    return lib.add_root(tmp_path / "phone")


def store(lib: Library, kind: MatchKind, records: list[FileRecord]) -> int:
    group = MatchGroup(kind, tuple(MatchMember(r.id) for r in records))
    MatchesRepo(lib.db).replace_run(kind, [group], matcher="test", matcher_version=1)
    return next(MatchesRepo(lib.db).iter_groups(kind)).id


def decided(lib: Library, group_id: int) -> dict[str, tuple[Choice, str]]:
    records = lib.files.get_many(MatchesRepo(lib.db).decisions(group_id))
    return {
        records[file_id].rel_path.as_posix(): (d.choice, d.reason)
        for file_id, d in MatchesRepo(lib.db).decisions(group_id).items()
    }


def similar_group(lib: Library, root: Root) -> int:
    """IMG_1234 and its edit beside it, and a shared copy in another folder."""
    edited_pair(root.path / "DCIM", 1234)
    shared = root.path / "WhatsApp" / "IMG-20200101-WA0001.jpg"
    shared.parent.mkdir(parents=True)
    shared.write_bytes(still_bytes(99))
    records = lib.index(root)
    return store(lib, MatchKind.SIMILAR_IMAGE, list(records.values()))


def suggest(lib: Library, kind: MatchKind, keeper_name: str) -> None:
    suggest_keepers(lib.db, kind, JobContext(), engine=PickByName(keeper_name))


def test_a_third_keeper_keeps_both_halves(lib: Library, root: Root) -> None:
    group = similar_group(lib, root)
    suggest(lib, MatchKind.SIMILAR_IMAGE, "IMG-20200101-WA0001.jpg")
    assert decided(lib, group) == {
        "WhatsApp/IMG-20200101-WA0001.jpg": (Choice.KEEP, "picked by the test"),
        "DCIM/IMG_1234.JPG": (Choice.KEEP, "original of IMG_E1234.JPG"),
        "DCIM/IMG_E1234.JPG": (Choice.KEEP, "edited version of IMG_1234.JPG"),
    }


@pytest.mark.parametrize(
    ("keeper", "other", "reason"),
    [
        ("IMG_E1234.JPG", "DCIM/IMG_1234.JPG", "original of IMG_E1234.JPG"),
        ("IMG_1234.JPG", "DCIM/IMG_E1234.JPG", "edited version of IMG_1234.JPG"),
    ],
)
def test_one_half_kept_keeps_the_other(
    lib: Library, root: Root, keeper: str, other: str, reason: str
) -> None:
    group = similar_group(lib, root)
    suggest(lib, MatchKind.SIMILAR_IMAGE, keeper)
    found = decided(lib, group)
    assert found[other] == (Choice.KEEP, reason)
    assert found["WhatsApp/IMG-20200101-WA0001.jpg"] == (
        Choice.REMOVE,
        f"duplicate of {keeper}",
    )


def test_both_halves_of_a_google_edit_in_a_burst_are_kept(lib: Library, root: Root) -> None:
    edited_pair(root.path, 1, style="google")
    (root.path / "IMG_2.JPG").write_bytes(still_bytes(2))
    group = store(lib, MatchKind.BURST, list(lib.index(root).values()))
    suggest(lib, MatchKind.BURST, "IMG_2.JPG")
    assert decided(lib, group) == {
        "IMG_2.JPG": (Choice.KEEP, "picked by the test"),
        "IMG_1.JPG": (Choice.KEEP, "original of IMG_1-edited.JPG"),
        "IMG_1-edited.JPG": (Choice.KEEP, "edited version of IMG_1.JPG"),
    }


def test_halves_in_different_folders_are_ordinary_copies(lib: Library, root: Root) -> None:
    pair = edited_pair(root.path / "a", 5)
    moved = root.path / "b" / pair.second.name
    moved.parent.mkdir()
    shutil.move(pair.second, moved)
    group = store(lib, MatchKind.SIMILAR_IMAGE, list(lib.index(root).values()))
    suggest(lib, MatchKind.SIMILAR_IMAGE, "IMG_5.JPG")
    assert decided(lib, group)["b/IMG_E5.JPG"] == (Choice.REMOVE, "duplicate of IMG_5.JPG")


def test_the_users_choice_still_wins(lib: Library, root: Root) -> None:
    group = similar_group(lib, root)
    edited = lib.records(root)["DCIM/IMG_E1234.JPG"].id
    MatchesRepo(lib.db).set_decisions(
        [Decision(group, edited, Choice.REMOVE, DecisionSource.USER, "mine")]
    )
    suggest(lib, MatchKind.SIMILAR_IMAGE, "IMG_1234.JPG")
    assert decided(lib, group)["DCIM/IMG_E1234.JPG"] == (Choice.REMOVE, "mine")


def test_an_unchanged_edit_found_as_an_exact_copy_is_kept(lib: Library, root: Root) -> None:
    pair = edited_pair(root.path, 77)
    shutil.copy2(pair.first, pair.second)
    shutil.copy2(pair.first, root.path / "backup.JPG")
    lib.index(root)
    ExactMatcher(lib.db).run(JobContext())
    suggest_keepers(lib.db, MatchKind.EXACT, JobContext(), engine=default_engine(MatchKind.EXACT))
    group = next(MatchesRepo(lib.db).iter_groups(MatchKind.EXACT)).id
    found = decided(lib, group)
    assert found["IMG_77.JPG"][0] is Choice.KEEP
    assert found["IMG_E77.JPG"][0] is Choice.KEEP
    assert found["backup.JPG"][0] is Choice.REMOVE
