"""The weekly calendar: which week a date belongs to, when its window closes, and the drand round
that opens every sealed forecast for that week.

A week is named by its Friday, the date SEC prints on its weekly report. The submission window for
week W closes on that Friday at 23:59 West Africa Time (UTC+1), the end of the week being estimated.
"""
from __future__ import annotations

import datetime as dt

WAT = dt.timezone(dt.timedelta(hours=1), "WAT")
CUTOFF_TIME = dt.time(23, 59)

# drand quicknet, the beacon Bittensor's timelock encryption uses (api.drand.sh .../info).
DRAND_CHAIN = "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"
DRAND_GENESIS = 1692803367
DRAND_PERIOD = 3
# A sealed key must name the first round after the deadline. This many later rounds are accepted
# too (60 seconds), so a miner whose library rounds differently is not punished for it.
REVEAL_TOLERANCE_ROUNDS = 20


def friday(day: dt.date | str) -> str:
    """The week a date belongs to, as its Friday (Monday to Sunday share one Friday)."""
    if isinstance(day, str):
        day = dt.date.fromisoformat(day)
    return (day + dt.timedelta(days=4 - day.weekday())).isoformat()


def shift(week: str, weeks: int) -> str:
    """The week `weeks` later (negative for earlier)."""
    return (dt.date.fromisoformat(week) + dt.timedelta(weeks=weeks)).isoformat()


def weeks_between(earlier: str, later: str) -> int:
    return (dt.date.fromisoformat(later) - dt.date.fromisoformat(earlier)).days // 7


def cutoff(week: str) -> dt.datetime:
    """When the window for `week` closes, as an aware UTC datetime."""
    local = dt.datetime.combine(dt.date.fromisoformat(week), CUTOFF_TIME, tzinfo=WAT)
    return local.astimezone(dt.timezone.utc)


def current_week(now: dt.datetime) -> str:
    """The week whose window is open at `now` (the next one once a Friday's cutoff has passed)."""
    week = friday(now.astimezone(WAT).date())
    return shift(week, 1) if now >= cutoff(week) else week


def round_time(round_number: int) -> int:
    """Unix time at which a drand quicknet round is published."""
    return DRAND_GENESIS + (round_number - 1) * DRAND_PERIOD


def round_at(unix_time: float) -> int:
    """The latest round published at or before `unix_time`."""
    return int((unix_time - DRAND_GENESIS) // DRAND_PERIOD) + 1


def reveal_round(week: str) -> int:
    """The first drand round published strictly after the week's cutoff."""
    deadline = cutoff(week).timestamp()
    return round_at(deadline) + 1


def reveal_round_ok(week: str, round_number: int) -> bool:
    first = reveal_round(week)
    return first <= round_number <= first + REVEAL_TOLERANCE_ROUNDS


def baseline_week(week: str, published: list[str] | set[str]) -> str | None:
    """The last published week at the cutoff: the newest week in `published` before `week`.

    `published` holds the weeks whose SEC file was out before the cutoff (live: weeks whose data
    manifest reached the chain before the cutoff block; replay: weeks at least two weeks earlier).
    """
    earlier = [w for w in published if w < week]
    return max(earlier) if earlier else None
