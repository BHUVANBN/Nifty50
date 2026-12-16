"""Capital tiers: which sleeves may trade real money at a given capital.

Promote when capital stays above the next threshold × (1 + promote_buffer) for
`promote_days` trading days AND that tier's sleeve has passed validation.
Demote at once when capital falls below the current tier's threshold.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from niftybot.config import Settings


def threshold(settings: Settings, tier: int) -> float:
    t = settings.tiers
    return {1: 0.0, 2: t.t2, 3: t.t3, 4: t.t4}[tier]


def tier_for(settings: Settings, capital: float) -> int:
    for tier in (4, 3, 2):
        if capital >= threshold(settings, tier):
            return tier
    return 1


@dataclass
class TierChange:
    old: int
    new: int
    live_sleeves: list[str]


class TierManager:
    def __init__(self, settings: Settings, tier: int = 1, days_above: int = 0):
        self.s = settings
        self.tier = tier
        self.days_above = days_above

    def sleeves_for(self, tier: int) -> list[str]:
        return [n for n, sl in self.s.sleeves.items() if sl.tier <= tier]

    def live_sleeves(self, sleeve_is_live: Callable[[str], bool]) -> list[str]:
        return [n for n in self.sleeves_for(self.tier) if sleeve_is_live(n)]

    def end_of_day(self, capital: float, validated: Callable[[str], bool],
                   sleeve_is_live: Callable[[str], bool] = lambda s: False) -> TierChange | None:
        old = self.tier
        if self.tier > 1 and capital < threshold(self.s, self.tier):
            self.tier = tier_for(self.s, capital)
            self.days_above = 0
        elif self.tier < 4:
            nxt = self.tier + 1
            need = threshold(self.s, nxt) * (1 + self.s.tiers.promote_buffer)
            self.days_above = self.days_above + 1 if capital >= need else 0
            nxt_sleeves = [n for n, sl in self.s.sleeves.items() if sl.tier == nxt]
            if (self.days_above >= self.s.tiers.promote_days
                    and nxt_sleeves and all(validated(n) for n in nxt_sleeves)):
                self.tier = nxt
                self.days_above = 0
        if self.tier != old:
            return TierChange(old, self.tier, self.live_sleeves(sleeve_is_live))
        return None
