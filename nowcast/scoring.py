"""Scoring: pay for skill above the last published figures.

Per target, skill = (baseline error - miner error) / max(baseline error, floor), clipped to [-1, 1].
The baseline is the last published value at the cutoff, so a miner that resubmits it scores exactly
0 and a miner that is exactly right scores 1 (unless the baseline was also exactly right). Forecast
and baseline are compared at the forecast file's precision (forecast.SIZE_DECIMALS, YIELD_DECIMALS):
a miner cannot send more digits than the file holds, so the baseline is not given more either.
Size error is the absolute log ratio; yield error is in yield points (fractions).
A week's score is 60% mean size skill plus 40% mean yield skill, every fund counted equally.
A missing target, or a forecast that cannot be opened, scores -1.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .forecast import SIZE_DECIMALS, YIELD_DECIMALS

SIZE_FLOOR = 0.005      # 0.5% as a log ratio
YIELD_FLOOR = 0.0005    # 0.05 yield points
SIZE_WEIGHT = 0.6
YIELD_WEIGHT = 0.4
ROLLING_WEEKS = 8
PROBATION_SHARE = 0.05
HISTORY_WEEKS = 2       # a fund is scored once it has this many published weeks up to the baseline


def skill(baseline_error: float, miner_error: float, floor: float) -> float:
    return max(-1.0, min(1.0, (baseline_error - miner_error) / max(baseline_error, floor)))


def size_error(predicted: float, truth: float) -> float:
    if not (predicted > 0 and truth > 0 and math.isfinite(predicted) and math.isfinite(truth)):
        return math.inf  # skill clips to -1
    ratio = predicted / truth
    return abs(math.log(ratio)) if ratio > 0 and math.isfinite(ratio) else math.inf


def yield_error(predicted: float, truth: float) -> float:
    error = abs(predicted - truth)
    return error if math.isfinite(error) else math.inf


@dataclass
class WeekScore:
    score: float | None             # None: nothing to score this week
    size: float | None = None       # mean size skill
    yield_: float | None = None     # mean yield skill
    size_targets: int = 0
    yield_targets: int = 0
    missing: int = 0
    per_target: dict = field(default_factory=dict)


def targets(baseline: dict[str, dict], truth: dict[str, dict], eligible: set[str] | None = None) -> tuple[list[str], list[str]]:
    """(size target keys, yield target keys) scorable this week: a valid baseline and a valid truth."""
    keys = sorted(k for k in baseline if k in truth and (eligible is None or k in eligible))
    size_keys = [k for k in keys if baseline[k].get("size") and truth[k].get("size")]
    yield_keys = [k for k in keys if baseline[k].get("yield") is not None and truth[k].get("yield") is not None]
    return size_keys, yield_keys


def score_week(
    forecast: dict[str, dict] | None,
    baseline: dict[str, dict],
    truth: dict[str, dict],
    eligible: set[str] | None = None,
) -> WeekScore:
    """Score one miner's forecast for one week. forecast=None means no valid forecast: -1 everywhere."""
    size_keys, yield_keys = targets(baseline, truth, eligible)
    if not size_keys and not yield_keys:
        return WeekScore(score=None)
    forecast = forecast or {}
    per_target: dict[str, dict] = {}
    missing = 0

    size_skills = []
    for key in size_keys:
        predicted = (forecast.get(key) or {}).get("size")
        if predicted is None:
            value = -1.0
            missing += 1
        else:
            t, b = truth[key]["size"], round(baseline[key]["size"], SIZE_DECIMALS)
            value = skill(size_error(b, t), size_error(round(predicted, SIZE_DECIMALS), t), SIZE_FLOOR)
        size_skills.append(value)
        per_target.setdefault(key, {})["size"] = value

    yield_skills = []
    for key in yield_keys:
        predicted = (forecast.get(key) or {}).get("yield")
        if predicted is None:
            value = -1.0
            missing += 1
        else:
            t, b = truth[key]["yield"], round(baseline[key]["yield"], YIELD_DECIMALS)
            value = skill(yield_error(b, t), yield_error(round(predicted, YIELD_DECIMALS), t), YIELD_FLOOR)
        yield_skills.append(value)
        per_target.setdefault(key, {})["yield"] = value

    size_mean = sum(size_skills) / len(size_skills) if size_skills else None
    yield_mean = sum(yield_skills) / len(yield_skills) if yield_skills else None
    if size_mean is None:
        score = yield_mean
    elif yield_mean is None:
        score = size_mean
    else:
        score = SIZE_WEIGHT * size_mean + YIELD_WEIGHT * yield_mean
    return WeekScore(score, size_mean, yield_mean, len(size_keys), len(yield_keys), missing, per_target)


def seasoned(history: dict[str, dict[str, dict]], baseline_week: str, weeks: int = HISTORY_WEEKS) -> set[str]:
    """Funds with a published size in each of the last `weeks` published weeks up to the baseline."""
    published = sorted(w for w in history if w <= baseline_week)[-weeks:]
    if len(published) < weeks:
        return set()
    sets = [{k for k, v in history[w].items() if v.get("size")} for w in published]
    return set.intersection(*sets)


def rolling(week_scores: list[float]) -> float:
    """Sum of the last (up to) 8 scored weeks divided by 8: a new miner's first week counts 1/8."""
    recent = week_scores[-ROLLING_WEEKS:]
    return sum(recent) / ROLLING_WEEKS


def weights(rolling_scores: dict[str, float], probation: set[str] | list[str], owner: str) -> dict[str, float]:
    """Miner weights summing to 1.

    Miners with a positive rolling score share the skill pool in proportion to it (linear).
    Miners on probation (complete, on-time forecasts, no scored week yet) split at most 5%.
    Whatever no miner earned goes to the owner hotkey, which Bittensor burns.
    """
    out: dict[str, float] = {}
    on_probation = sorted(set(probation) - set(rolling_scores))
    pool = PROBATION_SHARE if on_probation else 0.0
    for hotkey in on_probation:
        out[hotkey] = pool / len(on_probation)
    skilled = {h: s for h, s in rolling_scores.items() if s > 0}
    total = sum(skilled.values())
    rest = 1.0 - pool
    if total > 0:
        for hotkey, s in skilled.items():
            out[hotkey] = out.get(hotkey, 0.0) + rest * s / total
    else:
        out[owner] = out.get(owner, 0.0) + rest
    return out
