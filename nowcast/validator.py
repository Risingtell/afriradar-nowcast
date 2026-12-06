"""The validator: collect sealed forecasts in the window, open them after the reveal round, score each
week when SEC publishes it, and keep weights on chain.

Each step is safe to repeat, so a validator can run from a scheduler every few hours:

    v = Validator(chain, signer, hotkey, netuid, state_path, cache_dir, labels)
    v.tick()

`labels` answers two questions: the label for a week once SEC has published it, and which weeks were
published before a given moment (that fixes each week's baseline).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import forecast as forecast_file
from . import scoring, seal, store, weeks

LOOKBACK_WEEKS = 3          # the commitment ring holds four weeks; read within three
REVEAL_GRACE_SECONDS = 120  # the chain reveals a timelocked record within a block or two of its round
SCORE_LOOKBACK_WEEKS = 8


class ArchiveLabels:
    """Labels from an archive, each treated as published `lag` weeks after its own cutoff."""

    def __init__(self, history: dict[str, dict[str, dict]], lag: int = 2):
        self.history = history
        self.lag = lag

    def published_at(self, week: str) -> float:
        return weeks.cutoff(weeks.shift(week, self.lag)).timestamp() - 3600

    def label(self, week: str, now: float) -> dict | None:
        return self.history.get(week) if week in self.history and now >= self.published_at(week) else None

    def published_before(self, moment: float) -> set[str]:
        return {w for w in self.history if self.published_at(w) < moment}


class Validator:
    def __init__(self, chain, signer, hotkey: str, netuid: int, state_path: Path | str, cache_dir: Path | str, labels,
                 allow_file_urls: bool = False):
        self.allow_file_urls = allow_file_urls  # tests only: never follow file:// links from the chain
        self.chain = chain
        self.signer = signer
        self.hotkey = hotkey
        self.netuid = netuid
        self.state_path = Path(state_path)
        self.cache = store.DirStore(cache_dir)
        self.labels = labels
        self.state = self._load()

    # state
    def _load(self) -> dict:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        return {"entries": {}, "scores": {}, "first": {}, "complete": {}, "scored": []}

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(self.state_path)

    def miners(self) -> list:
        # Every neuron but the owner and this validator. On a small subnet every neuron holds a validator
        # permit, so permits say nothing; a hotkey that never commits a forecast is simply never scored.
        owner = self.chain.owner_hotkey(self.netuid)
        return [n for n in self.chain.metagraph(self.netuid) if n.hotkey not in (owner, self.hotkey)]

    def _fetch(self, entry: dict) -> bytes:
        return store.fetch(entry["cid"], entry["url"], self.cache, allow_file=self.allow_file_urls)

    # 1. collect during the window: record each on-time file commitment and keep a copy of the file
    def collect(self, week: str) -> None:
        deadline = weeks.cutoff(week).timestamp()
        entries = self.state["entries"].setdefault(week, {})
        for n in self.miners():
            ch = self.chain.read_channel(self.netuid, n.hotkey, seal.file_channel(week))
            if ch.data is None or ch.block is None:
                continue
            try:
                parsed = seal.parse_file_commitment(ch.data)
            except seal.SealError:
                continue
            if parsed["week"] != week:
                continue
            on_time = self.chain.block_time(ch.block) <= deadline
            entry = entries.get(n.hotkey)
            if entry and entry["cid"] == parsed["cid"]:
                pass
            elif entry and entry["status"] != "late" and not on_time:
                # A late re-commit cannot replace an on-time file; it is ignored.
                continue
            else:
                entry = {"cid": parsed["cid"], "url": parsed["url"], "block": ch.block, "status": "pending" if on_time else "late"}
                entries[n.hotkey] = entry
            first = self.state["first"].get(n.hotkey)
            if first is None or week < first:
                self.state["first"][n.hotkey] = week
            if entry["status"] == "pending":
                try:
                    self._fetch(entry)
                except seal.SealError:
                    pass  # tried again when opening
                kc = self.chain.read_channel(self.netuid, n.hotkey, seal.key_channel(week))
                if kc.reveal_round is not None:
                    entry["reveal_round"] = kc.reveal_round

    # 2. open after the reveal round: the chain has decrypted every file key
    def open(self, week: str, now: float, baseline: dict | None = None) -> None:
        first = weeks.reveal_round(week)
        reveal_by = weeks.round_time(first + weeks.REVEAL_TOLERANCE_ROUNDS) + REVEAL_GRACE_SECONDS
        if now < weeks.round_time(first):
            return
        for hotkey, entry in self.state["entries"].get(week, {}).items():
            if entry["status"] != "pending":
                continue
            seen = entry.get("reveal_round")
            if seen is not None and not weeks.reveal_round_ok(week, seen):
                entry["status"] = "wrong reveal round"
                continue
            kc = self.chain.read_channel(self.netuid, hotkey, seal.key_channel(week))
            key = None
            for block, text in kc.revealed:
                try:
                    parsed = seal.parse_key_commitment(text)
                except seal.SealError:
                    continue
                if parsed["week"] == week and parsed["cid"] == entry["cid"]:
                    if self.chain.block_time(block) <= reveal_by:
                        key = parsed["key"]
                    else:
                        entry["status"] = "revealed too late"
            if key is None:
                if entry["status"] == "pending" and now > reveal_by:
                    entry["status"] = "no key"
                continue
            try:
                blob = self._fetch(entry)
                plaintext = seal.open_sealed(blob, key, seal.aad(self.netuid, week, hotkey))
                targets = forecast_file.parse(plaintext, netuid=self.netuid, week=week, hotkey=hotkey)
            except seal.SealError as exc:
                entry["status"] = f"cannot open: {exc}"
                continue
            except forecast_file.ForecastError as exc:
                entry["status"] = f"bad file: {exc}"
                continue
            entry["status"] = "ok"
            entry["forecast"] = targets
            if baseline and complete(targets, baseline):
                done = self.state["complete"].setdefault(hotkey, [])
                if week not in done:
                    done.append(week)

    # 3. score a week once SEC has published it
    def score(self, week: str, now: float) -> bool:
        if week in self.state["scored"]:
            return False
        if not any(first <= week for first in self.state["first"].values()):
            return False  # nobody had joined yet
        truth = self.labels.label(week, now)
        if truth is None:
            return False
        published = self.labels.published_before(weeks.cutoff(week).timestamp())
        base_week = weeks.baseline_week(week, published)
        if base_week is None:
            return False
        history = {w: self.labels.label(w, now) for w in published}
        eligible = scoring.seasoned({w: h for w, h in history.items() if h}, base_week)
        baseline = self.labels.label(base_week, now)
        entries = self.state["entries"].get(week, {})
        for hotkey, first in self.state["first"].items():
            if first > week:
                continue
            entry = entries.get(hotkey)
            result = scoring.score_week(entry.get("forecast") if entry and entry["status"] == "ok" else None, baseline, truth, eligible)
            if result.score is not None:
                self.state["scores"].setdefault(hotkey, {})[week] = result.score
        self.state["scored"].append(week)
        return True

    # 4. weights
    def weights(self) -> dict[str, float]:
        rolling = {h: scoring.rolling([s for _, s in sorted(ws.items())]) for h, ws in self.state["scores"].items() if ws}
        probation = {h for h, done in self.state["complete"].items() if done and h not in rolling}
        return scoring.weights(rolling, probation, self.chain.owner_hotkey(self.netuid))

    def push_weights(self) -> dict[int, float]:
        by_hotkey = {n.hotkey: n.uid for n in self.chain.metagraph(self.netuid)}
        w = {by_hotkey[h]: v for h, v in self.weights().items() if h in by_hotkey}
        total = sum(w.values())
        if total <= 0:
            return {}
        uids = sorted(w)
        values = [w[u] / total for u in uids]
        self.chain.set_weights(self.signer, self.netuid, uids, values)
        return dict(zip(uids, values))

    def tick(self, now: float | None = None) -> dict:
        """One scheduled run: collect, open, score and set weights. Returns what it did."""
        now = time.time() if now is None else now
        open_week = weeks.current_week(dt_from(now))
        report = {"collected": [], "scored": []}
        for back in range(0, LOOKBACK_WEEKS + 1):
            week = weeks.shift(open_week, -back)
            self.collect(week)
            published = self.labels.published_before(weeks.cutoff(week).timestamp())
            base_week = weeks.baseline_week(week, published)
            self.open(week, now, self.labels.label(base_week, now) if base_week else None)
            report["collected"].append(week)
        for back in range(0, SCORE_LOOKBACK_WEEKS + 1):
            week = weeks.shift(open_week, -back)
            if self.score(week, now):
                report["scored"].append(week)
        report["weights"] = self.push_weights()
        self.save()
        return report


def complete(targets: dict, baseline: dict) -> bool:
    """A forecast for every figure the baseline week has: what probation asks of a new miner."""
    for key, base in baseline.items():
        mine = targets.get(key) or {}
        if base.get("size") and not mine.get("size"):
            return False
        if base.get("yield") is not None and mine.get("yield") is None:
            return False
    return True


def dt_from(unix_time: float):
    import datetime as dt
    return dt.datetime.fromtimestamp(unix_time, dt.timezone.utc)
