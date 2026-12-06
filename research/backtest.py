"""Backtest simple nowcast models against the 'last published week' baseline.

At the Friday cutoff of week W, the newest SEC file is for W-2 (10-12 day lag).
Skill per target = (baseline_error - model_error) / max(baseline_error, floor), clipped to [-1, 1].
"""
import csv, math, statistics as st, sys, collections

path = sys.argv[1]
YIELD_FLOOR = 0.0005   # 0.05 percentage points
SIZE_FLOOR = 0.005     # 0.5% (log ratio)

rows = list(csv.DictReader(open(path, encoding="utf-8")))
weeks = sorted({r["week_ended"] for r in rows})
widx = {w: i for i, w in enumerate(weeks)}
y = collections.defaultdict(dict); n = collections.defaultdict(dict)
for r in rows:
    if r["flags"]:
        continue  # flagged by the parser (unit errors, odd bands, recovered rows)
    i = widx[r["week_ended"]]
    if r["yield_wtd"]:
        v = float(r["yield_wtd"])
        if -0.5 < v < 1.0:
            y[r["fund"]][i] = v
    if r["nav_ngn"] and float(r["nav_ngn"]) > 0:
        n[r["fund"]][i] = math.log(float(r["nav_ngn"]))

def skill(eb, em, floor):
    return max(-1.0, min(1.0, (eb - em) / max(eb, floor)))

def run(series, models, floor):
    res = {m: [] for m in models}
    for f, s in series.items():
        for t in sorted(s):
            b = t - 2  # last published at the cutoff
            if b not in s:
                continue
            hist = [k for k in range(b - 13, b + 1) if k in s]
            if len(hist) < 13:
                continue
            actual, base = s[t], s[b]
            eb = abs(base - actual)
            for name, fn in models.items():
                p = fn(s, b, f)
                if p is None:
                    continue
                res[name].append(skill(eb, abs(p - actual), floor))
    return res

def common_drift(series):
    # median one-week change across funds, per published week
    d = {}
    for i in range(1, len(weeks)):
        ch = [s[i] - s[i - 1] for s in series.values() if i in s and i - 1 in s]
        d[i] = st.median(ch) if ch else 0.0
    return d

yd = common_drift(y)
ymodels = {
    "persistence (baseline)": lambda s, b, f: s[b],
    "4-week average": lambda s, b, f: st.mean(s[k] for k in range(b - 3, b + 1)) if all(k in s for k in range(b - 3, b + 1)) else None,
    "8-week linear trend": lambda s, b, f: (lambda xs: xs[-1] + 2 * (xs[-1] - xs[0]) / 7)([s[k] for k in range(b - 7, b + 1)]) if all(k in s for k in range(b - 7, b + 1)) else None,
    "common drift x2": lambda s, b, f: s[b] + 2 * yd.get(b, 0.0),
}
nmodels = {
    "persistence (baseline)": lambda s, b, f: s[b],
    "12-week median growth x2": lambda s, b, f: s[b] + 2 * st.median(s[k] - s[k - 1] for k in range(b - 11, b + 1) if k in s and k - 1 in s),
    "4-week mean growth x2": lambda s, b, f: s[b] + 2 * st.mean(s[k] - s[k - 1] for k in range(b - 3, b + 1) if k in s and k - 1 in s),
}

def report(title, res):
    print(title)
    for m, v in res.items():
        if not v:
            continue
        pos = sum(1 for x in v if x > 0) / len(v)
        print(f"  {m:28s} n={len(v):5d} mean={st.mean(v):+.3f} median={st.median(v):+.3f} positive={pos:.0%}")

print("weeks", len(weeks), weeks[0], weeks[-1])
report("YIELD (week-to-date, annualised)", run(y, ymodels, YIELD_FLOOR))
report("SIZE (log NAV)", run(n, nmodels, SIZE_FLOOR))
