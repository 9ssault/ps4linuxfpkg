"""Thermal policy: profiles as curves, and a pure decision function.

The decision is pure so the loop can be replayed against a synthetic temperature
series in tests, which is the only way to know a ramp/plateau/oscillation is
handled before it matters on a hot APU.
"""
from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Profile:
    name: str
    hot_mc: int          # step down one rung at or above this
    cool_mc: int         # step up one rung at or below this
    dwell_s: float       # minimum time between rung changes
    min_khz: int         # floor: never drop below this clock
    label: str


PROFILES: dict[str, Profile] = {
    "quiet": Profile(
        name="quiet", hot_mc=72_000, cool_mc=62_000, dwell_s=25,
        min_khz=800_000, label="quiet — cool and slow, for idle and music",
    ),
    "balanced": Profile(
        name="balanced", hot_mc=80_000, cool_mc=70_000, dwell_s=15,
        min_khz=1_200_000, label="balanced — everyday desktop",
    ),
    "stream": Profile(
        name="stream", hot_mc=78_000, cool_mc=68_000, dwell_s=10,
        min_khz=1_400_000, label="stream — protect encode, never below 1.4 GHz",
    ),
    "max": Profile(
        name="max", hot_mc=87_000, cool_mc=76_000, dwell_s=30,
        min_khz=1_600_000, label="max — full clock until it hurts",
    ),
}

ORDER = ("quiet", "balanced", "stream", "max")
DEFAULT = "balanced"

#: Emergency floor temperature. Deliberately not hwmon's temp1_crit: the PS4
#: fan driver reports 75 C as its trip point, which is a normal working
#: temperature on this APU and would cap the machine at idle.
DEFAULT_CRIT_MC = 90_000


def clamp_floor(profile: Profile, states: list[int]) -> int:
    """Highest index the profile permits, i.e. the slowest rung it will accept."""
    allowed = [i for i, khz in enumerate(states) if khz >= profile.min_khz]
    return max(allowed) if allowed else len(states) - 1


@dataclass(frozen=True)
class Decision:
    index: int
    reason: str | None      # "hot" | "cool" | "critical" | None
    temperature_mc: int


def decide(
    *,
    index: int,
    states: list[int],
    profile: Profile,
    temperature_mc: int,
    now: float,
    last_change: float,
    crit_mc: int | None,
) -> Decision:
    """One control step.

    Rules, in priority order:
      1. critical is immediate — no dwell, no hysteresis, straight to the floor.
      2. a change needs the dwell timer to have elapsed, so a sensor wobbling on
         the threshold cannot sawtooth the clock.
      3. step down on hot, step up on cool, never past the profile floor.
    """
    last = len(states) - 1
    floor = max(clamp_floor(profile, states), 0)

    if crit_mc is not None and temperature_mc >= crit_mc:
        return Decision(index=last, reason="critical", temperature_mc=temperature_mc)

    if now - last_change < profile.dwell_s:
        return Decision(index=index, reason=None, temperature_mc=temperature_mc)

    if temperature_mc >= profile.hot_mc:
        new = min(index + 1, floor)
        if new != index:
            return Decision(index=new, reason="hot", temperature_mc=temperature_mc)

    if temperature_mc <= profile.cool_mc and index > 0:
        return Decision(index=index - 1, reason="cool", temperature_mc=temperature_mc)

    return Decision(index=index, reason=None, temperature_mc=temperature_mc)


def with_profile(base: Profile, **changes) -> Profile:
    return replace(base, **changes)