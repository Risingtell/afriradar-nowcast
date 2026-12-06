"""Forecasting models. The reference miner ships with the subnet so anyone can join on day one.

All models see only what was published at the cutoff: the weekly labels up to the baseline week.
"""
from __future__ import annotations

import statistics

from .weeks import weeks_between


def baseline(history: dict[str, dict[str, dict]], baseline_week: str) -> dict[str, dict]:
    """Resubmit the last published figures. Scores exactly 0."""
    return {k: {"size": v.get("size"), "yield": v.get("yield")} for k, v in history[baseline_week].items()}


def reference(history: dict[str, dict[str, dict]], baseline_week: str, target_week: str, lookback: int = 12) -> dict[str, dict]:
    """Size: the fund's median week-on-week growth over the last 12 published weeks, projected to the
    target week. Yield: the last published value (no simple yield model beats it in the backtest)."""
    published = sorted(w for w in history if w <= baseline_week)
    gap = weeks_between(baseline_week, target_week)
    out: dict[str, dict] = {}
    for key, last in history[baseline_week].items():
        sizes = [history[w].get(key, {}).get("size") for w in published[-(lookback + 1):]]
        ratios = [b / a for a, b in zip(sizes, sizes[1:]) if a and b]
        size = last.get("size")
        if size and ratios:
            size = size * statistics.median(ratios) ** gap
        out[key] = {"size": size, "yield": last.get("yield")}
    return out
