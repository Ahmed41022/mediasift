from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from typing import ClassVar

import pytest

from mediasift.core.types import FileRecord, MediaMetadata, RuleScore
from mediasift.keeper.engine import TIE_REASON, Candidate, KeeperEngine, PluginRule, Rule
from tests.keeper.helpers import cand


class Fixed(Rule):
    """Scores from a table by file id; files not in it score 0."""

    def __init__(self, name: str, values: Mapping[int, float], reason: str = "") -> None:
        self.name = name
        self.values = values
        self.reason = reason or f"good {name}"

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        return RuleScore(self.values.get(candidate.id, 0.0), self.reason)


def group(*ids: int) -> list[Candidate]:
    return [cand(i) for i in ids]


def test_the_best_weighted_total_wins() -> None:
    engine = KeeperEngine([(Fixed("a", {1: 1, 2: 0}), 1.0), (Fixed("b", {2: 1}), 3.0)])
    choice = engine.choose(group(1, 2, 3))
    assert choice.keeper_id == 2
    assert [r.file_id for r in choice.ranking] == [2, 1, 3]
    assert choice.reason == "kept: good b"


def test_values_are_spread_so_scale_does_not_matter() -> None:
    # Rule "big" has huge values, but with weight 1 it counts no more than "small" with 1.
    big = Fixed("big", {1: 1_000_000, 2: 0})
    small = Fixed("small", {2: 0.001, 1: 0})
    choice = KeeperEngine([(big, 1.0), (small, 2.0)]).choose(group(1, 2))
    assert choice.keeper_id == 2


def test_a_hard_rule_beats_any_weight() -> None:
    hard = Fixed("hard", {3: 1}, "in a read-only folder")
    soft = Fixed("soft", {1: 100, 2: 50})
    choice = KeeperEngine([(soft, 1000.0)], hard=[hard]).choose(group(1, 2, 3))
    assert choice.keeper_id == 3
    assert choice.margin == 1.0
    assert choice.reasons[0] == "in a read-only folder"


def test_hard_rules_apply_in_order() -> None:
    first = Fixed("first", {1: 1, 2: 1})
    second = Fixed("second", {2: 1, 3: 5})
    choice = KeeperEngine([], hard=[first, second]).choose(group(1, 2, 3))
    assert [r.file_id for r in choice.ranking] == [2, 1, 3]


def test_a_tie_goes_to_the_first_indexed_file() -> None:
    engine = KeeperEngine([(Fixed("same", {1: 5, 2: 5, 3: 5}), 1.0)])
    choice = engine.choose(group(3, 1, 2))
    assert choice.keeper_id == 1
    assert choice.reasons == ()
    assert choice.reason == TIE_REASON
    assert choice.margin == 0.0


def test_a_rule_that_scores_all_alike_gives_no_reason() -> None:
    same = Fixed("same", {1: 2, 2: 2, 3: 2}, "same everywhere")
    differs = Fixed("differs", {2: 1})
    choice = KeeperEngine([(same, 10.0), (differs, 1.0)]).choose(group(1, 2, 3))
    assert choice.keeper_id == 2
    assert choice.reasons == ("good differs",)


def test_reasons_are_the_largest_leads_at_most_three() -> None:
    rules = [
        (Fixed(n, {1: 1}, f"reason {n}"), w) for n, w in zip("abcde", [1, 5, 3, 4, 2], strict=True)
    ]
    choice = KeeperEngine(rules).choose(group(1, 2))
    assert choice.reasons == ("reason b", "reason d", "reason c")
    assert choice.reason == "kept: reason b, reason d, reason c"


def test_a_reason_that_joins_others_is_said_once_and_counts_for_each() -> None:
    hard = Fixed("hard", {1: 1}, "larger (4×3), sharper")
    names = ["sharper", "larger (4×3)", "in Pictures", "older"]
    rules = [(Fixed(n, {1: 1}, n), 9.0 - i) for i, n in enumerate(names)]
    choice = KeeperEngine(rules, hard=[hard]).choose(group(1, 2))
    assert choice.reason == "kept: larger (4×3), sharper, in Pictures"


def test_only_whole_reasons_are_left_out_as_already_said() -> None:
    hard = Fixed("hard", {1: 1}, "in Pictures/Trip")
    rules = [(Fixed("a", {1: 1}, "in Pictures"), 2.0), (Fixed("b", {1: 1}, "b"), 1.0)]
    choice = KeeperEngine(rules, hard=[hard]).choose(group(1, 2))
    assert choice.reasons == ("in Pictures/Trip", "in Pictures", "b")


def test_only_rules_where_the_keeper_beats_the_runner_up_give_reasons() -> None:
    # The keeper is worse than the runner-up on "c"; that is no reason to keep it.
    rules = [(Fixed("a", {1: 1}), 5.0), (Fixed("c", {2: 1}), 1.0)]
    choice = KeeperEngine(rules).choose(group(1, 2))
    assert choice.keeper_id == 1
    assert choice.reasons == ("good a",)
    assert choice.margin == pytest.approx(4 / 6)


@pytest.mark.parametrize("seed", range(10))
def test_input_order_never_changes_the_result(seed: int) -> None:
    rng = random.Random(seed)
    ids = list(range(1, 9))
    # Several files share values, so that ties are broken too.
    rules = [
        (Fixed(f"r{n}", {i: float(rng.randint(0, 2)) for i in ids}), float(rng.randint(1, 4)))
        for n in range(4)
    ]
    hard = [Fixed("h", {i: float(rng.randint(0, 1)) for i in ids})]
    engine = KeeperEngine(rules, hard=hard)
    expected = engine.choose(group(*ids))
    for _ in range(10):
        shuffled = group(*ids)
        rng.shuffle(shuffled)
        again = engine.choose(shuffled)
        assert again.keeper_id == expected.keeper_id
        assert [r.file_id for r in again.ranking] == [r.file_id for r in expected.ranking]
        assert again.reason == expected.reason


def test_eligible_limits_the_keeper() -> None:
    engine = KeeperEngine([(Fixed("a", {1: 3, 2: 2, 3: 1}), 1.0)])
    choice = engine.choose(group(1, 2, 3), eligible={2, 3})
    assert choice.keeper_id == 2
    assert choice.reasons == ("good a",)  # compared with file 3, ranked below it
    with pytest.raises(ValueError, match="eligible"):
        engine.choose(group(1, 2), eligible={9})


def test_the_keeper_is_compared_with_another_file_not_its_own_other_name() -> None:
    one, twin, other = cand(1, inode=7, nlink=2), cand(2, inode=7, nlink=2), cand(3)
    rule = Fixed("a", {1: 1, 2: 1})
    choice = KeeperEngine([(rule, 1.0)]).choose([one, twin, other])
    assert choice.keeper_id == 1
    assert choice.reasons == ("good a",)


def test_a_single_file_is_its_own_keeper() -> None:
    choice = KeeperEngine([(Fixed("a", {}), 1.0)]).choose(group(4))
    assert choice.keeper_id == 4
    assert choice.margin == 1.0


def test_scores_of_every_rule_are_in_the_ranking() -> None:
    engine = KeeperEngine([(Fixed("a", {1: 1}), 1.0)], hard=[Fixed("h", {})])
    ranked = engine.choose(group(1, 2)).ranking[0]
    assert set(ranked.scores) == {"a", "h"}
    assert ranked.spread == {"a": 1.0}


def test_bad_set_ups_are_refused() -> None:
    with pytest.raises(ValueError, match="unique"):
        KeeperEngine([(Fixed("a", {}), 1.0)], hard=[Fixed("a", {})])
    with pytest.raises(ValueError, match="weight"):
        KeeperEngine([(Fixed("a", {}), -1.0)])
    with pytest.raises(ValueError, match="without files"):
        KeeperEngine([]).choose([])
    with pytest.raises(ValueError, match="twice"):
        KeeperEngine([]).choose([cand(1), cand(1)])


def test_a_rule_returning_nonsense_is_an_error() -> None:
    class Short(Rule):
        name = "short"

        def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
            return RuleScore(0)

        def score_group(self, group: Sequence[Candidate]) -> Sequence[RuleScore]:
            return []

    with pytest.raises(ValueError, match="returned 0 scores"):
        KeeperEngine([(Short(), 1.0)]).choose(group(1, 2))
    with pytest.raises(ValueError, match="nan"):
        KeeperEngine([(Fixed("n", {1: float("nan")}), 1.0)]).choose(group(1, 2))


def test_core_plugin_rules_run_through_the_adapter() -> None:
    class Wider:
        name = "wider"

        def score(
            self,
            candidate: FileRecord,
            metadata: MediaMetadata | None,
            group: tuple[FileRecord, ...],
        ) -> RuleScore:
            assert len(group) == 2
            return RuleScore(float(metadata.width or 0) if metadata else 0.0, "wider")

    files = [cand(1, meta=MediaMetadata(width=10)), cand(2, meta=MediaMetadata(width=20))]
    choice = KeeperEngine([(PluginRule(Wider()), 1.0)]).choose(files)
    assert choice.keeper_id == 2
    assert choice.reason == "kept: wider"


def test_the_engine_lists_the_features_its_rules_read() -> None:
    class Reads(Fixed):
        features: ClassVar[dict[str, int]] = {"sharpness": 1}

    engine = KeeperEngine([(Reads("a", {}), 1.0)], hard=[Fixed("b", {})])
    assert engine.features == {"sharpness": 1}
