from __future__ import annotations

import dataclasses
import random
from datetime import datetime
from pathlib import Path, PurePosixPath

import pytest

from mediasift.core.config import KeeperSettings
from mediasift.core.types import MatchKind, MediaMetadata
from mediasift.keeper import default_engine
from mediasift.keeper.rules import (
    AvoidFolderRule,
    FolderPatterns,
    HardLinkRule,
    NameRule,
    OldestRule,
    PreferFolderRule,
    ReadOnlyRule,
    RootRankRule,
    ShallowPathRule,
    folder_rules,
)
from tests.keeper.helpers import BASE_MTIME_NS, ROOT, cand

READ_ONLY = dataclasses.replace(ROOT, id=2, path=Path("/archive"), read_only=True)


def values(rule: object, *candidates: object) -> list[float]:
    group = list(candidates)
    return [score.value for score in rule.score_group(group)]  # type: ignore[attr-defined]


# --- folders --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("folder", "pattern", "found"),
    [
        ("/x/DCIM/100CANON", "dcim", "DCIM"),
        ("/x/Pictures", "PICTURES", "Pictures"),
        ("/x/WhatsApp Images/Sent", "WhatsApp*", "WhatsApp Images"),
        ("/x/my downloads", "Downloads", None),
        ("/x/Pictures/Saved", "pictures/saved", "Saved"),
        ("/x/Pictures/Saved", "*/Saved", "Saved"),
        ("/x/صور الكاميرا", "صور الكاميرا", "صور الكاميرا"),
        ("/x/Café", "café", "Café"),  # decomposed accent in the setting
    ],
)
def test_folder_patterns(folder: str, pattern: str, found: str | None) -> None:
    assert FolderPatterns([pattern]).match(PurePosixPath(folder)) == found


def test_the_root_folder_itself_counts() -> None:
    root = dataclasses.replace(ROOT, path=Path("/home/me/Camera"))
    scores = PreferFolderRule().score_group([cand(1, "a.jpg", root=root)])
    assert scores[0].value == 1.0
    assert scores[0].reason == "in Camera"


def test_prefer_and_avoid_folders() -> None:
    camera, chat, plain = cand(1, "DCIM/Camera/a.jpg"), cand(2, "WhatsApp/Media/a.jpg"), cand(3)
    assert values(PreferFolderRule(), camera, chat, plain) == [1.0, 0.0, 0.0]
    assert values(AvoidFolderRule(), camera, chat, plain) == [1.0, 0.0, 1.0]
    assert AvoidFolderRule().score_group([chat])[0].reason == "in WhatsApp, a folder of copies"


def test_backup_folders_are_neither_preferred_nor_avoided() -> None:
    backup = cand(1, "backup/a.jpg")
    assert values(PreferFolderRule(), backup) == [0.0]
    assert values(AvoidFolderRule(), backup) == [1.0]


def test_settings_replace_the_built_in_lists() -> None:
    avoid, prefer = folder_rules(KeeperSettings(prefer_folders=("Keep",), avoid_folders=("Old",)))
    assert values(prefer, cand(1, "Keep/a.jpg"), cand(2, "Camera/a.jpg")) == [1.0, 0.0]
    assert values(avoid, cand(1, "Old/a.jpg"), cand(2, "Downloads/a.jpg")) == [0.0, 1.0]
    avoid, prefer = folder_rules(None)
    assert values(avoid, cand(1, "Downloads/a.jpg")) == [0.0]


# --- other rules ----------------------------------------------------------------------


def test_read_only_root() -> None:
    scores = ReadOnlyRule().score_group([cand(1), cand(2, root=READ_ONLY)])
    assert [s.value for s in scores] == [0.0, 1.0]
    assert scores[1].reason == "in a read-only folder"


def test_root_rank() -> None:
    ranked = dataclasses.replace(ROOT, id=3, path=Path("/main"), prefer_rank=5)
    scores = RootRankRule().score_group([cand(1), cand(2, root=ranked)])
    assert [s.value for s in scores] == [0.0, 5.0]
    assert scores[1].reason == "in preferred folder main"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("IMG_1234.jpg", 1.0),
        ("img_1234.JPG", 1.0),
        ("DSC01234.jpg", 1.0),
        ("DSCF0001.jpg", 1.0),
        ("PXL_20230101_101010123.jpg", 1.0),
        ("20230101_123456.jpg", 1.0),
        ("VID_20230101_123456.mp4", 1.0),
        ("P1010001.jpg", 1.0),
        ("holiday.jpg", 0.0),
        ("صورة ١.jpg", 0.0),
        ("IMG_0001 copy.JPG", -1.0),
        ("copy of song.mp3", -1.0),
        ("IMG_1234 (1).jpg", -1.0),
        ("IMG_1234 - Copy.jpg", -1.0),
        ("IMG_1234_edited.jpg", -1.0),
        ("صورة - نسخة.jpg", -1.0),
        ("نسخة من IMG_1234.jpg", -1.0),
    ],
)
def test_original_looking_names(name: str, value: float) -> None:
    assert values(NameRule(), cand(1, name)) == [value]


def test_arabic_copy_loses_to_the_plain_name() -> None:
    choice = default_engine(MatchKind.EXACT).choose(
        [cand(1, "صورة - نسخة.jpg"), cand(2, "صورة.jpg")]
    )
    assert choice.keeper_id == 2
    assert "name not marked as a copy" in choice.reasons


def test_oldest_prefers_the_date_taken_then_the_modified_time() -> None:
    old = MediaMetadata(taken_at=datetime(2019, 5, 1, 10, 0))
    new = MediaMetadata(taken_at=datetime(2020, 5, 1, 10, 0))
    scores = OldestRule().score_group([cand(1, meta=new), cand(2, meta=old)])
    assert scores[1].value > scores[0].value
    assert scores[1].reason == "taken earlier (2019-05-01 10:00)"
    early, late = cand(3, mtime_ns=BASE_MTIME_NS), cand(4, mtime_ns=BASE_MTIME_NS + 10**9)
    first, second = OldestRule().score_group([early, late])
    assert first.value > second.value
    assert first.reason.startswith("older file (")


def test_shorter_path() -> None:
    assert values(ShallowPathRule(), cand(1, "a/b/c.jpg"), cand(2, "c.jpg")) == [-3.0, -1.0]


def test_hard_links() -> None:
    linked = cand(1, inode=9, nlink=2)
    assert values(HardLinkRule(), linked, cand(2)) == [1.0, 0.0]


# --- the default rules for exact copies -------------------------------------------------


def test_a_read_only_file_is_kept_over_everything_else() -> None:
    best_otherwise = cand(1, "DCIM/IMG_0001.jpg")
    locked = cand(2, "Downloads/deep/er/IMG_0001 copy.jpg", root=READ_ONLY)
    choice = default_engine(MatchKind.EXACT).choose([best_otherwise, locked])
    assert choice.keeper_id == 2
    assert choice.reason.startswith("kept: in a read-only folder")


@pytest.mark.parametrize("seed", range(30))
def test_a_file_in_an_avoided_folder_never_beats_a_preferred_one(seed: int) -> None:
    rng = random.Random(seed)
    names = ["IMG_0001.jpg", "photo.jpg", "IMG_0001 (1).jpg"]
    preferred = cand(
        rng.randint(1, 50),
        f"Pictures/{'x/' * rng.randint(0, 4)}{rng.choice(names)}",
        mtime_ns=BASE_MTIME_NS + rng.randint(0, 10**12),
    )
    ranked = dataclasses.replace(ROOT, id=4, prefer_rank=rng.randint(0, 3))
    avoided = cand(
        rng.randint(51, 100),
        f"WhatsApp/{rng.choice(names)}",
        root=ranked,
        mtime_ns=BASE_MTIME_NS + rng.randint(0, 10**12),
        inode=rng.choice([0, 5]),
        nlink=rng.choice([1, 2]),
    )
    for kind in (MatchKind.EXACT, MatchKind.SIMILAR_IMAGE):
        choice = default_engine(kind).choose([avoided, preferred])
        assert choice.keeper_id == preferred.id, kind


def test_the_planted_original_name_wins_among_exact_copies() -> None:
    files = [
        cand(1, "backup/IMG_0001 copy.JPG"),
        cand(2, "صور العائلة/صورة ١.jpg"),
        cand(3, "2023/IMG_0001.jpg"),
    ]
    choice = default_engine(MatchKind.EXACT).choose(files)
    assert choice.keeper_id == 3
    assert choice.reason == "kept: original camera name"
