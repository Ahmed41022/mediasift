"""Editable rules on generated groups: unchanged defaults, what each level does, what is fixed."""

from __future__ import annotations

import random

import pytest

from mediasift.core.config import KeeperSettings
from mediasift.core.errors import ConfigError
from mediasift.core.types import MatchKind, MediaMetadata, MediaType
from mediasift.keeper import RuleChanges, RuleSet, built_in_engine, default_engine
from mediasift.keeper.engine import KeeperChoice, KeeperEngine
from mediasift.keeper.rules import DEFAULT_AVOID, DEFAULT_PREFER
from mediasift.keeper.ruleset import FACTORS, LOCKED_KINDS, RULE_TEXTS, RuleSetInfo
from tests.keeper.helpers import cand
from tests.keeper.random_groups import random_group

KINDS = tuple(MatchKind)
EDITABLE = tuple(kind for kind in MatchKind if kind not in LOCKED_KINDS)
GROUPS = 250


def rule_set(
    kind: MatchKind, changes: RuleChanges | None = None, settings: KeeperSettings | None = None
) -> RuleSet:
    return RuleSet(kind, built_in_engine, settings, changes)


def changed(kind: MatchKind, **parts: object) -> RuleSet:
    return rule_set(kind).changed_by(RuleChanges(**parts))  # type: ignore[arg-type]


def outcome(choice: KeeperChoice) -> tuple[object, ...]:
    ranking = [(r.file_id, r.hard, r.soft, dict(r.spread)) for r in choice.ranking]
    return ranking, choice.reasons, choice.margin, choice.rival_id


def codes(info: RuleSetInfo, *, ordered: bool) -> list[str]:
    return [rule.code for rule in info.rules if rule.ordered is ordered]


def assert_same_choices(kind: MatchKind, one: KeeperEngine, other: KeeperEngine) -> None:
    rng = random.Random(83)
    for _ in range(GROUPS):
        group = random_group(kind, rng)
        assert outcome(one.choose(group)) == outcome(other.choose(group))


# --------------------------------------------------------------------------- unchanged


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("settings", [None, KeeperSettings(("misc",), ("DCIM", "صور*"))])
def test_without_changes_every_choice_is_the_built_in_one(
    kind: MatchKind, settings: KeeperSettings | None
) -> None:
    built_in = built_in_engine(kind, settings)
    assert_same_choices(kind, default_engine(kind, settings), built_in)
    same = default_engine(kind, settings)
    assert [r.name for r in same.hard] == [r.name for r in built_in.hard]
    assert [(r.name, w) for r, w in same.rules] == [(r.name, w) for r, w in built_in.rules]


@pytest.mark.parametrize("kind", EDITABLE)
def test_setting_everything_to_normal_changes_nothing(kind: MatchKind) -> None:
    levels = {rule.code: "normal" for rule in rule_set(kind).info().rules if not rule.fixed}
    assert levels
    asked = changed(kind, levels=levels, folders_first=False)
    assert not asked.changes and not asked.info().changed
    # Also when it is written so by hand and never tidied up.
    assert_same_choices(
        kind, default_engine(kind, None, RuleChanges(levels)), built_in_engine(kind)
    )


@pytest.mark.parametrize("kind", KINDS)
def test_every_rule_is_described_in_the_order_it_applies(kind: MatchKind) -> None:
    info, engine = rule_set(kind).info(), built_in_engine(kind)
    assert codes(info, ordered=True) == [rule.name for rule in engine.hard]
    assert codes(info, ordered=False) == [rule.name for rule, _ in engine.rules]
    for rule in info.rules:
        words = RULE_TEXTS[rule.code]
        assert (rule.title, rule.text) == (words.title, words.text)
        assert rule.text.endswith(".") and rule.level == rule.built_in_level == "normal"
        assert rule.fixed is (rule.levels == ("normal",)) is bool(rule.why_fixed)
        if rule.ordered and not rule.fixed and rule.code != "avoid_folder":
            assert rule.cost, f"{rule.code} does not say what turning it off can cost"
    assert info.editable is (kind in EDITABLE)
    assert info.editable or info.note


# --------------------------------------------------------------------------- levels


@pytest.mark.parametrize("kind", EDITABLE)
def test_the_levels_of_weighed_rules_change_only_their_weight(kind: MatchKind) -> None:
    before = {rule.name: weight for rule, weight in built_in_engine(kind).rules}
    for code in before:
        for level in ("low", "high"):
            after = {r.name: w for r, w in changed(kind, levels={code: level}).engine().rules}
            assert after == {**before, code: before[code] * FACTORS[level]}
    assert FACTORS["off"] == 0 < FACTORS["low"] < FACTORS["normal"] == 1 < FACTORS["high"]


def test_a_level_changes_which_file_is_kept() -> None:
    # Name (4) and shorter path (1) speak for one file, the older date (2) for the other.
    named = cand(1, "IMG_0001.jpg", mtime_ns=2 * 10**18)
    older = cand(2, "a/b/other.jpg", mtime_ns=10**18)
    keep = {
        level: default_engine(MatchKind.EXACT, None, RuleChanges({"name": level})).choose(
            [named, older]
        )
        for level in ("off", "low", "normal", "high")
    }
    assert {level: choice.keeper_id for level, choice in keep.items()} == {
        "off": 2,
        "low": 1,
        "normal": 1,
        "high": 1,
    }
    assert keep["low"].margin < keep["normal"].margin < keep["high"].margin


@pytest.mark.parametrize("kind", EDITABLE)
def test_a_rule_that_is_off_adds_neither_score_nor_reason(kind: MatchKind) -> None:
    rng = random.Random(4)
    groups = [random_group(kind, rng) for _ in range(100)]
    for rule in rule_set(kind).info().rules:
        if rule.fixed:
            continue
        engine = changed(kind, levels={rule.code: "off"}).engine()
        assert rule.code not in {r.name for r in engine.hard} | {r.name for r, _ in engine.rules}
        for group in groups:
            choice = engine.choose(group)
            assert all(rule.code not in ranked.scores for ranked in choice.ranking)
            leads = engine.compare(choice.ranking[0], choice.ranking[-1])
            assert rule.code not in {lead.name for lead in leads}


@pytest.mark.parametrize("kind", EDITABLE)
def test_with_everything_off_there_is_still_one_keeper_always_the_same(kind: MatchKind) -> None:
    levels = {rule.code: "off" for rule in rule_set(kind).info().rules if not rule.fixed}
    engine = changed(kind, levels=levels).engine()
    assert [rule.name for rule in engine.hard] == ["read_only"] and engine.rules == ()
    rng = random.Random(5)
    for _ in range(100):
        group = random_group(kind, rng)
        locked = [c.id for c in group if c.root.read_only]
        first = engine.choose(group)
        assert first.keeper_id == min(locked or [c.id for c in group])
        rng.shuffle(group)
        assert outcome(engine.choose(group)) == outcome(first)


def test_first_puts_a_quality_rule_before_the_others_of_its_sort() -> None:
    kind = MatchKind.SIMILAR_AUDIO
    tagged = MediaMetadata(codec="mp3", bitrate=128_000, artist="فيروز", extra={"lossless": False})
    bare = MediaMetadata(codec="flac", bitrate=700_000, extra={"lossless": True})
    audio = MediaType.AUDIO
    group = [cand(1, "a.mp3", meta=tagged, media=audio), cand(2, "a.flac", meta=bare, media=audio)]
    assert built_in_engine(kind).choose(group).keeper_id == 2
    asked = changed(kind, levels={"sound_tags": "first"})
    assert codes(asked.info(), ordered=True) == [
        "read_only",
        "sound_tags",
        "lossless",
        "sound_quality",
    ]
    assert asked.engine().choose(group).keeper_id == 1
    # Two that are first keep their built-in order.
    both = asked.changed_by(RuleChanges({"sound_quality": "first"}))
    assert codes(both.info(), ordered=True)[1:] == ["sound_quality", "sound_tags", "lossless"]


def test_only_meaningful_levels_are_offered() -> None:
    video = {r.code: r.levels for r in rule_set(MatchKind.SIMILAR_VIDEO).info().rules}
    assert video["video_resolution"] == ("off", "normal", "first")
    # They ignore what the careful rules know: before those they would keep enlarged copies.
    assert video["larger_picture"] == video["more_bits"] == ("off", "normal")
    assert video["name"] == ("off", "low", "normal", "high")
    exact = {r.code: r.levels for r in rule_set(MatchKind.EXACT).info().rules}
    assert exact["avoid_folder"] == ("off", "normal")  # a rule in order, with nothing beside it


# --------------------------------------------------------------------------- folders


@pytest.mark.parametrize("kind", EDITABLE)
def test_folders_first_puts_them_before_quality_but_after_read_only(kind: MatchKind) -> None:
    asked = changed(kind, folders_first=True)
    names = [rule.name for rule in asked.engine().hard]
    assert names[:3] == ["read_only", "avoid_folder", "prefer_folder"]
    assert not {"avoid_folder", "prefer_folder"} & {r.name for r, _ in asked.engine().rules}
    rng, decided = random.Random(6), 0
    for _ in range(200):
        group = random_group(kind, rng)
        keeper = asked.engine().choose(group).keeper
        if any(c.root.read_only for c in group):
            assert keeper.root.read_only
            continue
        clean = [c for c in group if not _in_copies(c.record.rel_path.as_posix())]
        assert not clean or not _in_copies(keeper.record.rel_path.as_posix())
        decided += bool(clean) and len(clean) < len(group)
    assert decided > 50


def _in_copies(path: str) -> bool:
    return path.startswith(("WhatsApp", "Downloads"))


def test_a_folder_rule_that_is_off_stays_off_when_folders_come_first() -> None:
    asked = changed(
        MatchKind.SIMILAR_VIDEO, levels={"avoid_folder": "off"}, folders_first=True
    ).engine()
    assert [rule.name for rule in asked.hard][:2] == ["read_only", "prefer_folder"]
    assert "avoid_folder" not in {rule.name for rule, _ in asked.rules}


@pytest.mark.parametrize("kind", EDITABLE)
def test_the_users_folders_count_in_every_kind(kind: MatchKind) -> None:
    ours, theirs = cand(2, "صور العائلة/x.jpg"), cand(1, "DCIM/x.jpg")
    assert built_in_engine(kind).choose([ours, theirs]).keeper_id == 1
    asked = changed(kind, folders={"صور العائلة": "prefer", "DCIM": "avoid"})
    assert asked.engine().choose([ours, theirs]).keeper_id == 2


def test_folders_from_the_rules_win_over_config_and_that_over_the_built_in() -> None:
    settings = KeeperSettings(prefer_folders=("Family", "Best"))
    asked = rule_set(MatchKind.EXACT, None, settings).changed_by(
        RuleChanges(folders={"family": "avoid", "Mine": "prefer", "downloads": "neutral"})
    )
    info = asked.info()
    assert info.folder_names("prefer") == ("Best", "Mine")
    assert info.folder_names("avoid") == (
        *(name for name in DEFAULT_AVOID if name != "Downloads"),
        "family",
    )
    assert info.folder_names("neutral") == ("downloads",)
    sources = {folder.name: folder.source for folder in info.folders}
    assert sources["Best"] == "config" and sources["WhatsApp*"] == "built-in"
    assert sources["Mine"] == sources["family"] == sources["downloads"] == "rules"
    # A folder of config.toml counts exactly as before when the rules do not name it.
    choice = asked.engine().choose([cand(1, "x/a.jpg"), cand(2, "Best/a.jpg")])
    assert choice.reasons[0] == "in Best"


def test_only_what_differs_is_kept() -> None:
    asked = changed(MatchKind.EXACT, folders={"Camera": "avoid", "Mine": "prefer", "x": "neutral"})
    assert asked.changes.folders == {"Camera": "avoid", "Mine": "prefer"}
    back = asked.changed_by(RuleChanges(folders={"camera": "prefer", "MINE": "neutral"}))
    assert not back.changes
    assert back.info().folder_names("prefer") == DEFAULT_PREFER


def test_an_emptied_list_does_not_bring_the_built_in_one_back() -> None:
    asked = changed(MatchKind.EXACT, folders=dict.fromkeys(DEFAULT_AVOID, "neutral"))
    assert "avoid_folder" not in {rule.name for rule in asked.engine().hard}
    group = [cand(1, "Downloads/a.jpg"), cand(2, "x/b.jpg")]
    assert asked.engine().choose(group).keeper_id == 1


# --------------------------------------------------------------------------- refused


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        (RuleChanges({"read_only": "off"}), "cannot be changed"),
        (RuleChanges({"read_only": "normal"}), "cannot be changed"),
        (RuleChanges({"nonsense": "off"}), "no rule 'nonsense'"),
        (RuleChanges({"lossless": "off"}), "no rule 'lossless'"),  # of another kind
        (RuleChanges({"name": "first"}), "can be off, low, normal, high"),
        (RuleChanges({"bitrate": "high"}), "can be off, normal, first"),
        (RuleChanges(folders={"a": "keep"}), "a folder is one of"),
        (RuleChanges(folders={" / ": "avoid"}), "not the name of a folder"),
        (RuleChanges(folders={"a\x00": "avoid"}), "not the name of a folder"),
        (RuleChanges(folders={"a\udcff": "avoid"}), "characters that are no text"),
        (RuleChanges(folders={"Mine": "avoid", "mine/": "prefer"}), "given twice"),
    ],
)
def test_changes_that_are_not_possible_are_refused_as_a_whole(
    changes: RuleChanges, problem: str
) -> None:
    with pytest.raises(ConfigError, match=problem):
        rule_set(MatchKind.SIMILAR_VIDEO).changed_by(changes)
    with pytest.raises(ConfigError, match=problem):
        rule_set(MatchKind.SIMILAR_VIDEO, changes)


@pytest.mark.parametrize("kind", sorted(LOCKED_KINDS))
def test_kinds_whose_decisions_no_rule_makes_cannot_be_edited(kind: MatchKind) -> None:
    info = rule_set(kind).info()
    assert all(rule.fixed for rule in info.rules)
    for changes in (
        RuleChanges({"duration": "off"}),
        RuleChanges({"name": "off"}),
        RuleChanges(folders={"a": "prefer"}),
        RuleChanges(folders_first=True),
    ):
        with pytest.raises(ConfigError, match="are fixed"):
            rule_set(kind).changed_by(changes)
    assert not rule_set(kind).changed_by(RuleChanges()).changes


def test_the_longest_video_is_the_first_fixed_rule_of_clips() -> None:
    first = rule_set(MatchKind.VIDEO_CLIP).info().rules[0]
    assert (first.code, first.fixed) == ("duration", True)
    assert first.why_fixed == "the other files are parts of the longest video"


# --------------------------------------------------------------------------- comparing two files


@pytest.mark.parametrize("kind", KINDS)
def test_what_the_rules_counted_adds_up_to_the_choice(kind: MatchKind) -> None:
    engine, rng = built_in_engine(kind), random.Random(7)
    ties = 0
    for _ in range(GROUPS):
        choice = engine.choose(random_group(kind, rng))
        by_id = {ranked.file_id: ranked for ranked in choice.ranking}
        assert choice.rival_id is not None
        best, rival = by_id[choice.keeper_id], by_id[choice.rival_id]
        leads = engine.compare(best, rival)
        net = sum(lead.counted if lead.ahead else -lead.counted for lead in leads)
        assert net == pytest.approx(choice.margin, abs=1e-6)
        deciding = [lead for lead in leads if lead.decided]
        assert all(lead.ahead and lead.counted > 0 for lead in deciding)
        ties += not deciding
        assert bool(deciding) is (choice.margin > 0)
        said = {lead.reason for lead in leads if lead.ahead}
        assert set(choice.reasons) <= said
        # The same rules seen from the other side.
        other = engine.compare(rival, best)
        assert [(lead.name, lead.ahead) for lead in other] == [
            (lead.name, not lead.ahead) for lead in leads
        ]
    assert ties < GROUPS / 4
