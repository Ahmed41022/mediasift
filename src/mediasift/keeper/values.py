"""Rules over one number for each file, for pictures, videos and sounds alike."""

from __future__ import annotations

import math
from abc import abstractmethod
from collections.abc import Sequence

from mediasift.core.types import RuleScore
from mediasift.keeper.engine import Candidate, Rule


def filled(values: Sequence[float | None]) -> list[float]:
    """Unknown values become the mean of the known ones: no opinion, neither good nor bad."""
    known = [value for value in values if value is not None]
    neutral = math.fsum(known) / len(known) if known else 0.0
    return [neutral if value is None else value for value in values]


class ValueRule(Rule):
    """A rule over one optional number per candidate; unknown values are neutral."""

    @abstractmethod
    def value(self, candidate: Candidate) -> float | None:
        """The candidate's number, or None when it is unknown."""

    @abstractmethod
    def reason(self, candidate: Candidate, value: float) -> str:
        """What the value says in favour of the candidate, in plain words."""

    def score(self, candidate: Candidate, group: Sequence[Candidate]) -> RuleScore:
        return self.score_group([candidate])[0]

    def score_group(self, group: Sequence[Candidate]) -> Sequence[RuleScore]:
        raw = [self.value(c) for c in group]
        values = filled(raw)
        return [
            RuleScore(value, "" if known is None else self.reason(c, value))
            for c, known, value in zip(group, raw, values, strict=True)
        ]


def bitrate_text(bits_per_second: int) -> str:
    """``2.4 Mbit/s``, or ``640 kbit/s`` below a megabit."""
    if bits_per_second >= 1_000_000:
        return f"{bits_per_second / 1_000_000:.1f} Mbit/s"
    return f"{round(bits_per_second / 1000)} kbit/s"
