"""Replay mode: run the subnet's scoring and weights over every archived week.

At the cutoff of week W the last published week is W-2 (SEC publishes 10 to 12 days late), and
week W is scored two weeks later, when its file is out. Weights at the cutoff of week T therefore
use the weeks scored up to T-2. Simulated miners show how the incentive treats each behaviour:

  baseline     resubmits the last published figures (scores 0 by construction)
  reference    the shipped reference miner
  noisy        the reference miner plus random error
  insider      knows the truth with small error (a miner with real information, e.g. flow data)
  stale        submits the week before the baseline (a lazy copy of old data)
  withholder   insider quality, but skips the weeks it feels unsure about
  late         the reference miner, joining halfway through (shows probation and the cold start)
  sybil-1..5   random spreads around the baseline from five hotkeys

Usage:
    python -m nowcast.replay [--seed 7] [--out data/replay]
"""
from __future__ import annotations

import argparse
import csv
import json
import random
from pathlib import Path

from . import dataset, models, scoring
from .weeks import shift

OWNER = "owner"
LAG_WEEKS = 2


def _noisy(forecast: dict[str, dict], rng: random.Random, size_sd: float, yield_sd: float) -> dict[str, dict]:
    out = {}
    for key, v in forecast.items():
        size = v.get("size")
        yld = v.get("yield")
        out[key] = {
            "size": size * (1 + rng.gauss(0, size_sd)) if size else None,
            "yield": yld + rng.gauss(0, yield_sd) if yld is not None else None,
        }
    return out


def forecasts_for(name: str, history: dict, base_week: str, week: str, rng: random.Random) -> dict | None:
    truth = history[week]
    if name == "baseline":
        return models.baseline(history, base_week)
    if name in ("reference", "late"):
        return models.reference(history, base_week, week)
    if name == "noisy":
        return _noisy(models.reference(history, base_week, week), rng, 0.03, 0.005)
    if name == "insider":
        return _noisy({k: v for k, v in truth.items() if k in history[base_week]}, rng, 0.004, 0.0008)
    if name == "withholder":
        if rng.random() < 0.3:
            return None
        return _noisy({k: v for k, v in truth.items() if k in history[base_week]}, rng, 0.004, 0.0008)
    if name == "stale":
        older = shift(base_week, -1)
        return models.baseline(history, older) if older in history else None
    if name.startswith("sybil"):
        return _noisy(models.baseline(history, base_week), rng, 0.05, 0.01)
    raise ValueError(name)


MINERS = ["baseline", "reference", "noisy", "insider", "stale", "withholder", "late"] + [f"sybil-{i}" for i in range(1, 6)]


def run(history: dict[str, dict[str, dict]], seed: int = 7) -> dict:
    rng = random.Random(seed)
    weeks = sorted(history)
    # A week is playable when its baseline (W-2) and the week before that are published.
    playable = [w for w in weeks if shift(w, -LAG_WEEKS) in history and shift(w, -LAG_WEEKS - 1) in history]
    late_start = playable[len(playable) // 2]
    scores: dict[str, dict[str, float]] = {m: {} for m in MINERS}  # miner -> week -> score
    started: dict[str, str] = {m: (late_start if m == "late" else playable[0]) for m in MINERS}
    rows = []
    for week in playable:
        base_week = shift(week, -LAG_WEEKS)
        eligible = scoring.seasoned(history, base_week)
        for miner in MINERS:
            if week < started[miner]:
                continue
            forecast = forecasts_for(miner, history, base_week, week, rng)
            result = scoring.score_week(forecast, history[base_week], history[week], eligible)
            if result.score is not None:
                scores[miner][week] = result.score

        # Weights at this week's cutoff use weeks scored by now (up to week - LAG).
        known = shift(week, -LAG_WEEKS)
        rolling, probation = {}, set()
        for miner in MINERS:
            if week < started[miner]:
                continue
            done = [s for w, s in sorted(scores[miner].items()) if w <= known]
            if done:
                rolling[miner] = scoring.rolling(done)
            else:
                probation.add(miner)
        w = scoring.weights(rolling, probation, OWNER)
        for miner in MINERS + [OWNER]:
            rows.append({
                "week": week,
                "miner": miner,
                "week_score": round(scores.get(miner, {}).get(week, float("nan")), 4) if miner != OWNER else "",
                "rolling": round(rolling[miner], 4) if miner in rolling else "",
                "probation": miner in probation,
                "weight": round(w.get(miner, 0.0), 4),
            })

    summary = {}
    for miner in MINERS + [OWNER]:
        mine = [r for r in rows if r["miner"] == miner]
        ws = list(scores.get(miner, {}).values())
        summary[miner] = {
            "weeks_scored": len(ws),
            "mean_week_score": round(sum(ws) / len(ws), 4) if ws else None,
            "beat_baseline_share": round(sum(s > 0 for s in ws) / len(ws), 3) if ws else None,
            "mean_weight": round(sum(r["weight"] for r in mine) / len(playable), 4),
        }
    return {"weeks": playable, "late_start": late_start, "summary": summary, "rows": rows}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nowcast.replay")
    parser.add_argument("--labels", type=Path, default=dataset.DEFAULT_PATH)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path, default=dataset.DEFAULT_PATH.parent / "replay")
    args = parser.parse_args(argv)
    result = run(dataset.load(args.labels), args.seed)
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "weights.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(result["rows"][0]))
        writer.writeheader()
        writer.writerows(result["rows"])
    meta = {k: result[k] for k in ("summary", "late_start")}
    meta["weeks"] = {"count": len(result["weeks"]), "first": result["weeks"][0], "last": result["weeks"][-1]}
    meta["seed"] = args.seed
    (args.out / "summary.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"{meta['weeks']['count']} weeks replayed, {meta['weeks']['first']} to {meta['weeks']['last']} (late miner joins {result['late_start']})")
    print(f"{'miner':<12} {'weeks':>5} {'mean score':>10} {'beat base':>9} {'mean weight':>11}")
    for miner, s in meta["summary"].items():
        ms = "" if s["mean_week_score"] is None else f"{s['mean_week_score']:+.3f}"
        bb = "" if s["beat_baseline_share"] is None else f"{s['beat_baseline_share']:.0%}"
        print(f"{miner:<12} {s['weeks_scored']:>5} {ms:>10} {bb:>9} {s['mean_weight']:>11.1%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
