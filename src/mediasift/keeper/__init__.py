"""Suggesting which file to keep.

``default_engine`` gives the built-in rule set for a kind of group. Rule sets the user can
edit come later; they will build a ``KeeperEngine`` from the same rules with other weights.
"""

from __future__ import annotations

from mediasift.core.config import KeeperSettings
from mediasift.core.types import MatchKind
from mediasift.keeper.engine import GroupRule, KeeperChoice, KeeperEngine
from mediasift.keeper.image_rules import (
    BytesPerPixelRule,
    ExposureRule,
    FormatRule,
    JpegQualityRule,
    MetadataRule,
    ResolutionRule,
    SharpnessRule,
)
from mediasift.keeper.rules import (
    HardLinkRule,
    NameRule,
    OldestRule,
    ReadOnlyRule,
    RootRankRule,
    ShallowPathRule,
    folder_rules,
)

__all__ = ["KeeperChoice", "KeeperEngine", "default_engine"]


def default_engine(kind: MatchKind, settings: KeeperSettings | None = None) -> KeeperEngine:
    """The built-in rules for a kind of group.

    Exact copies have the same content, so only where they are and what they are called
    matters, and a file in a folder of copies is never kept over one elsewhere (a hard rule).
    Similar pictures differ in quality, which comes first; a folder of copies only weighs
    heavily there, so that the one full-size original is not lost because it sits in Downloads.
    Still, avoided plus preferred folder outweigh every other rule that is not about the
    picture, so of two equally good pictures one in a folder of copies never beats one in a
    preferred folder. In both, a file in a read-only folder is kept first: it cannot be
    removed anyway.
    """
    avoid, prefer = folder_rules(settings)
    common: list[tuple[GroupRule, float]] = [
        (prefer, 8.0),
        (RootRankRule(), 6.0),
        (HardLinkRule(), 5.0),
        (NameRule(), 4.0),
        (OldestRule(), 2.0),
        (ShallowPathRule(), 1.0),
    ]
    if kind is MatchKind.EXACT:
        return KeeperEngine(common, hard=[ReadOnlyRule(), avoid])
    pictures: list[tuple[GroupRule, float]] = [
        (ResolutionRule(), 12.0),
        (JpegQualityRule(), 8.0),
        (SharpnessRule(), 6.0),
        (MetadataRule(), 5.0),
        (avoid, 12.0),
        (BytesPerPixelRule(), 2.0),
        (ExposureRule(), 2.0),
        (FormatRule(), 1.0),
    ]
    return KeeperEngine(pictures + common, hard=[ReadOnlyRule()])
