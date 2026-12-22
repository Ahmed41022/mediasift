"""Ranks the files of a group and explains the choice of keeper.

How a group is ranked, so that it is explainable and never changes between runs:

1. **Hard rules**, in order, compared by their raw values: a file a hard rule prefers always
   ranks above one it does not, whatever the other rules say (a read-only file, which cannot
   be removed anyway, is kept over a removable one).
2. **Weighted soft rules**: each rule's values are spread to 0..1 within the group (worst to
   best), multiplied by the rule's weight and summed. Spreading makes a weight mean the same
   for every rule whatever the scale of its values. A rule that scores every file the same adds
   nothing, and gives no reason.
3. **Ties** go to the file indexed first (lowest id), then the path: stable from run to run
   and independent of the order the files come in.

The reason shown is the keeper's own wording from the one to three rules that set it apart
most from the runner-up, hard rules first.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

from mediasift.core.plugins import KeeperRule
from mediasift.core.types import RuleScore
from mediasift.match.decisions import Candidate

__all__ = [
    "Candidate",
    "GroupRule",
    "KeeperChoice",
    "KeeperEngine",
    "PluginRule",
    "Ranked",
    "Rule",
    "RuleLead",
]

MAX_REASONS = 3
TIE_REASON = "kept: nothing sets the files apart, so the first one found"
# Values closer than this count as equal: float noise must not decide anything.
_EPSILON = 1e-9


class GroupRule(Protocol):
    """Scores every candidate of a group at once. Higher is better."""

    @property
    def name(self) -> str: ...

    @property
    def features(self) -> Mapping[str, int]:
        """Cached features the rule reads, by name, with their versions."""
        ...

    def score_group(self, group: Sequence[Candidate]) -> Sequence[RuleScore]:
        """One score per candidate, in the order given."""
        ...


class Rule(ABC):
    """Base of the built-in rules: score one candidate, seeing the whole group."""

    name = "rule"
    features: Mapping[str, int] = MappingProxyType({})
    about_others = False
    """The reason says in what a file is better than others of the group, not a fact of its own."""

    @abstractmethod
    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        """Higher is better; only the order within the group matters."""

    def score_group(self, group: Sequence[Candidate]) -> Sequence[RuleScore]:
        return [self.score(candidate, group) for candidate in group]


class PluginRule:
    """Runs a ``core.plugins.KeeperRule``, which sees records and metadata only."""

    features: Mapping[str, int] = MappingProxyType({})

    def __init__(self, rule: KeeperRule) -> None:
        self._rule = rule
        self.name = rule.name

    def score_group(self, group: Sequence[Candidate]) -> Sequence[RuleScore]:
        records = tuple(c.record for c in group)
        return [self._rule.score(c.record, c.metadata, records) for c in group]


@dataclass(frozen=True, slots=True)
class Ranked:
    """One candidate's place: raw hard values, weighted soft total, every rule's score.

    ``spread`` is each soft rule's value spread to 0..1 within the group.
    """

    candidate: Candidate
    hard: tuple[float, ...]
    soft: float
    scores: Mapping[str, RuleScore]
    spread: Mapping[str, float]

    @property
    def file_id(self) -> int:
        return self.candidate.id


@dataclass(frozen=True, slots=True)
class KeeperChoice:
    """The keeper of a group, the full ranking (best first) and why.

    ``margin`` is how clearly the keeper won, 0..1: 1 when a hard rule decided, the soft
    lead over the runner-up as a share of all soft weight otherwise, 0 for a tie broken by
    id. ``rival_id`` is the file the reasons and the margin compare the keeper with, None when
    no file ranks below it.
    """

    keeper: Candidate
    ranking: tuple[Ranked, ...]
    reasons: tuple[str, ...]
    margin: float
    rival_id: int | None = None

    @property
    def keeper_id(self) -> int:
        return self.keeper.id

    @property
    def reason(self) -> str:
        if not self.reasons:
            return TIE_REASON
        return "kept: " + ", ".join(self.reasons)


@dataclass(frozen=True, slots=True)
class RuleLead:
    """How one rule tells a file from another file of its group.

    ``ahead``: the rule prefers the first file; ``reason`` is always the wording of the file it
    prefers, true beside the other one (it may be empty). ``hard``: the rule comes before
    everything after it. ``counted``, 0..1, is how much the rule had to say: 1 for the
    first hard rule that tells the two apart, as nothing after it counts; 0 for every rule after
    that one; else the lead as a share of all soft weight, as in ``KeeperChoice.margin``.
    ``decided``: it is on the winning side, and counted.
    """

    name: str
    ahead: bool
    hard: bool
    counted: float
    decided: bool
    reason: str


class KeeperEngine:
    """Chooses a keeper with hard rules first, then weighted soft rules.

    ``rules`` are the soft rules with their weights; ``hard`` the hard rules, most important
    first. Rule names must be unique: they key the scores of a ranking.
    """

    def __init__(
        self, rules: Sequence[tuple[GroupRule, float]], *, hard: Sequence[GroupRule] = ()
    ) -> None:
        names = [rule.name for rule in hard] + [rule.name for rule, _ in rules]
        if len(set(names)) != len(names):
            raise ValueError(f"rule names must be unique: {', '.join(names)}")
        for rule, weight in rules:
            if not math.isfinite(weight) or weight < 0:
                raise ValueError(f"weight of {rule.name} must be a finite number >= 0")
        self.hard = tuple(hard)
        self.rules = tuple(rules)
        self._total_weight = sum(weight for _, weight in rules)

    @property
    def features(self) -> Mapping[str, int]:
        found: dict[str, int] = {}
        for rule in (*self.hard, *(rule for rule, _ in self.rules)):
            found.update(rule.features)
        return found

    def rank(self, candidates: Sequence[Candidate]) -> tuple[Ranked, ...]:
        """All candidates, best first."""
        group = sorted(candidates, key=_stable_key)
        if len({c.id for c in group}) != len(group):
            raise ValueError("a file is in the group twice")
        hard = [_checked(rule, group) for rule in self.hard]
        soft = [(rule, weight, _checked(rule, group)) for rule, weight in self.rules]
        spreads = {rule.name: _spread([s.value for s in scores]) for rule, _, scores in soft}
        ranked = []
        for i, candidate in enumerate(group):
            scores = {rule.name: found[i] for rule, found in zip(self.hard, hard, strict=True)}
            scores.update({rule.name: found[i] for rule, _, found in soft})
            spread = {name: values[i] for name, values in spreads.items()}
            total = math.fsum(weight * spread[rule.name] for rule, weight, _ in soft)
            hard_values = tuple(_quantize(found[i].value) for found in hard)
            ranked.append(Ranked(candidate, hard_values, _quantize(total), scores, spread))
        ranked.sort(key=lambda r: (tuple(-v for v in r.hard), -r.soft, _stable_key(r.candidate)))
        return tuple(ranked)

    def choose(
        self,
        candidates: Sequence[Candidate],
        *,
        eligible: Collection[int] | None = None,
        against: Collection[int] | None = None,
    ) -> KeeperChoice:
        """The best candidate whose id is in ``eligible`` (any candidate when it is None).

        Reasons compare the keeper with the best file below it, preferring one in ``against``.
        """
        if not candidates:
            raise ValueError("a group without files has no keeper")
        ranking = self.rank(candidates)
        allowed = [r for r in ranking if eligible is None or r.file_id in eligible]
        if not allowed:
            raise ValueError("no candidate is eligible to be kept")
        best = allowed[0]
        below = ranking[ranking.index(best) + 1 :]
        # Another name of the same file says nothing about why this one is better.
        rivals = [r for r in below if r.candidate.identity != best.candidate.identity] or below
        if against is not None:
            rivals = [r for r in rivals if r.file_id in against] or rivals
        if not rivals:
            return KeeperChoice(best.candidate, ranking, (), 1.0)
        return KeeperChoice(
            best.candidate,
            ranking,
            self._reasons(best, rivals[0]),
            self._margin(best, rivals[0]),
            rivals[0].file_id,
        )

    def compare(self, one: Ranked, other: Ranked) -> tuple[RuleLead, ...]:
        """Every rule that tells two files of one ranking apart: the hard rules in their order,
        then the soft ones, the greatest difference first."""
        found: list[RuleLead] = []
        for i, rule in enumerate(self.hard):
            if one.hard[i] != other.hard[i]:
                ahead, first = one.hard[i] > other.hard[i], not found
                reason = _between(rule, one, other) if ahead else _between(rule, other, one)
                found.append(RuleLead(rule.name, ahead, True, float(first), first, reason))
        settled = bool(found)
        soft: list[tuple[float, RuleLead]] = []
        for rule, weight in self.rules:
            lead = one.spread[rule.name] - other.spread[rule.name]
            if abs(lead) <= _EPSILON or weight <= 0:
                continue
            ahead = lead > 0
            wins = not settled and one.soft != other.soft and ahead is (one.soft > other.soft)
            points = weight * abs(lead)
            counted = 0.0 if settled else points / self._total_weight
            reason = (one if ahead else other).scores[rule.name].reason
            soft.append((points, RuleLead(rule.name, ahead, False, counted, wins, reason)))
        soft.sort(key=lambda item: -item[0])
        return (*found, *(lead for _, lead in soft))

    def _reasons(self, best: Ranked, rival: Ranked) -> tuple[str, ...]:
        found: list[str] = []
        for i, rule in enumerate(self.hard):
            if best.hard[i] > rival.hard[i]:
                found.append(_between(rule, best, rival) or best.scores[rule.name].reason)
        lead = [
            (weight * (best.spread[rule.name] - rival.spread[rule.name]), n, rule.name)
            for n, (rule, weight) in enumerate(self.rules)
            if best.spread[rule.name] > rival.spread[rule.name] + _EPSILON and weight > 0
        ]
        lead.sort(key=lambda item: (-item[0], item[1]))
        found.extend(best.scores[name].reason for _, _, name in lead)
        wordings = {score.reason for score in best.scores.values()}
        return _said_once(found, wordings)

    def _margin(self, best: Ranked, rival: Ranked) -> float:
        if best.hard != rival.hard:
            return 1.0
        if self._total_weight <= 0:
            return 0.0
        return max(0.0, min(1.0, (best.soft - rival.soft) / self._total_weight))


def _between(rule: GroupRule, better: Ranked, worse: Ranked) -> str:
    """What ``rule`` says for ``better`` beside ``worse``.

    Most rules state a fact of the file, which is true beside any other. One that says in what a
    file is better than others of its group (``about_others``) is asked about these two alone:
    "higher resolution" is true beside a small copy, and not beside a blurred one of the same
    size. It is empty when these two alone are not told apart: a third file showed the difference.
    """
    if not getattr(rule, "about_others", False):
        return better.scores[rule.name].reason
    first, second = _checked(rule, [better.candidate, worse.candidate])
    return first.reason if _quantize(first.value) > _quantize(second.value) else ""


def _said_once(found: Sequence[str], wordings: Collection[str]) -> tuple[str, ...]:
    """The first reasons, without those that an earlier one already contains.

    One rule may join the ``wordings`` of others ("higher resolution (4000×3000), sharper"):
    each of them then counts towards MAX_REASONS.
    """
    kept: list[str] = []
    points = 0
    for reason in found:
        if points >= MAX_REASONS:
            break
        if reason and not any(_contains(earlier, reason) for earlier in kept):
            kept.append(reason)
            joined = [w for w in wordings if w != reason and _contains(reason, w)]
            points += max(1, len(joined))
    return tuple(kept)


def _contains(reason: str, part: str) -> bool:
    """Whether ``part`` is one or more whole items of the comma-separated ``reason``."""
    return bool(part) and f", {part}, " in f", {reason}, "


def _stable_key(candidate: Candidate) -> tuple[int, str]:
    return candidate.id, str(candidate.record.path)


def _checked(rule: GroupRule, group: Sequence[Candidate]) -> Sequence[RuleScore]:
    scores = rule.score_group(group)
    if len(scores) != len(group):
        raise ValueError(f"rule {rule.name} returned {len(scores)} scores for {len(group)} files")
    for score in scores:
        if not math.isfinite(score.value):
            raise ValueError(f"rule {rule.name} returned {score.value}")
    return scores


def _quantize(value: float) -> float:
    """Round away float noise so that equal sums compare equal."""
    return round(value, 9)


def _spread(values: Sequence[float]) -> list[float]:
    """Values mapped to 0 (worst) .. 1 (best); all 0 when they are all equal."""
    low, high = min(values), max(values)
    if high - low <= _EPSILON:
        return [0.0] * len(values)
    return [(value - low) / (high - low) for value in values]
