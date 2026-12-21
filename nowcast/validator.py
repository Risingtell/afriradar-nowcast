"""The validator: collect sealed forecasts in the window, open them after the reveal round, score each
week when SEC publishes it, and keep weights on chain.

Each step is safe to repeat, so a validator can run from a scheduler every few hours:

    v = Validator(chain, signer, hotkey, netuid, state_path, cache_dir, labels)
    v.tick()

`labels` answers two questions: the label for a week once SEC has published it, and which weeks were
published before a given moment (that fixes each week's baseline).

Nothing a miner sends can stop a run: every miner's commitment, file and forecast is handled on its
own, and a failure there only sets that miner's status. A file that cannot be fetched is retried for
a day; a file that does not open or parse is final, since the CID fixes its content.
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

from . import forecast as forecast_file
from . import scoring, seal, store, weeks

LOOKBACK_WEEKS = 3               # the commitment ring holds four weeks; read within three
RETRY_SECONDS = 24 * 3600        # keep looking for a key or a file this long after the cutoff
FETCH_BUDGET_SECONDS = 600       # network fetching per run; the rest waits for the next run
PREFETCH_BACKOFF_SECONDS = 6 * 3600  # in the window, retry a failed download at most this often
FINAL_AFTER_ATTEMPTS = 2         # "file not found" needs this many failed attempts after the cutoff
SCORE_LOOKBACK_WEEKS = 8


class FetchDeferred(Exception):
    """This run's fetch budget is spent: the entry waits for the next run, with nothing decided."""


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
        self._fetch_end = math.inf
        self._now = time.time()
        self._read_errors: list[str] = []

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

    def _read(self, hotkey: str, channel: int):
        """One miner's channel, or None when it cannot be read: noted, tried again next run, and never
        a reason to stop reading the other miners."""
        try:
            return self.chain.read_channel(self.netuid, hotkey, channel)
        except Exception as exc:
            self._read_errors.append(f"read {hotkey[:12]} channel {channel}: {type(exc).__name__}: {exc}"[:300])
            return None

    def _fetch(self, entry: dict, cutoff: float) -> bytes:
        """The entry's file. FetchDeferred when the run's budget is spent (nothing recorded);
        store.FetchError when every source failed (the attempt is recorded on the entry, and
        separately counted when made after the week's cutoff)."""
        kept = self.cache.has(entry["cid"])
        if kept is not None:
            return kept
        if entry.get("tried_at") == self._now:
            raise store.FetchError("already tried in this run")  # one attempt per run, counted once
        if time.monotonic() > self._fetch_end:
            raise FetchDeferred()
        try:
            return store.fetch(entry["cid"], entry["url"], self.cache, allow_file=self.allow_file_urls)
        except store.FetchError:
            entry["attempts"] = entry.get("attempts", 0) + 1
            entry["tried_at"] = self._now
            if self._now > cutoff:
                entry["late_attempts"] = entry.get("late_attempts", 0) + 1
            raise

    # 1. collect during the window: record each on-time file commitment and keep a copy of the file
    def collect(self, week: str) -> None:
        deadline = weeks.cutoff(week).timestamp()
        entries = self.state["entries"].setdefault(week, {})
        for n in self.miners():
            ch = self._read(n.hotkey, seal.file_channel(week))
            if ch is None or not isinstance(ch.data, str) or ch.block is None:
                continue
            try:
                parsed = seal.parse_file_commitment(ch.data)
            except Exception:
                continue
            if parsed["week"] != week:
                continue
            on_time = self.chain.block_time(ch.block) <= deadline
            entry = entries.get(n.hotkey)
            if entry and entry["cid"] == parsed["cid"]:
                pass
            elif entry and entry["status"] != "late" and not on_time:
                continue  # a late re-commit cannot replace an on-time file
            else:
                entry = {"cid": parsed["cid"], "url": parsed["url"], "block": ch.block, "status": "pending" if on_time else "late"}
                entries[n.hotkey] = entry
            # A miner joins with its first on-time forecast. Posting after the cutoff on the day it arrives
            # must not cost it a -1 for a week it could not have entered, nor its probation.
            first = self.state["first"].get(n.hotkey)
            if entry["status"] != "late" and (first is None or week < first):
                self.state["first"][n.hotkey] = week
            if entry["status"] == "pending":
                kc = self._read(n.hotkey, seal.key_channel(week))
                if kc is not None and kc.reveal_round is not None:
                    entry["reveal_round"] = kc.reveal_round
                if entry.get("attempts") and self._now - entry.get("tried_at", 0) < PREFETCH_BACKOFF_SECONDS:
                    continue  # failed recently: a dead or dripping link must not eat every run's budget
                try:
                    self._fetch(entry, deadline)
                except Exception:
                    pass  # tried again when opening

    # 2. open after the reveal round: the chain has decrypted every file key
    def open(self, week: str, now: float, baseline: dict | None = None) -> None:
        if now < weeks.round_time(weeks.reveal_round(week)):
            return
        cutoff = weeks.cutoff(week).timestamp()
        give_up = now > cutoff + RETRY_SECONDS
        pending = [(h, e) for h, e in self.state["entries"].get(week, {}).items() if e["status"] == "pending"]
        pending.sort(key=lambda he: (he[1].get("attempts", 0), he[0]))  # fewest failed tries first
        for hotkey, entry in pending:
            seen = entry.get("reveal_round")
            if seen is not None and not weeks.reveal_round_ok(week, seen):
                entry["status"] = "wrong reveal round"
                continue
            kc = self._read(hotkey, seal.key_channel(week))
            if kc is None:
                continue  # unreadable now is not the same as withheld: decided on a later run
            key = _revealed_key(kc.revealed, week, entry["cid"])
            if key is None:
                if give_up:
                    entry["status"] = "no key"
                continue
            try:
                blob = self._fetch(entry, cutoff)
            except FetchDeferred:
                continue
            except store.FetchError:
                if give_up and entry.get("late_attempts", 0) >= FINAL_AFTER_ATTEMPTS:
                    entry["status"] = "file not found"
                continue
            try:
                plaintext = seal.open_sealed(blob, key, seal.aad(self.netuid, week, hotkey))
                targets = forecast_file.parse(plaintext, netuid=self.netuid, week=week, hotkey=hotkey)
            except seal.SealError as exc:
                entry["status"] = f"cannot open: {exc}"
                continue
            except forecast_file.ForecastError as exc:
                entry["status"] = f"bad file: {exc}"
                continue
            except Exception as exc:  # anything else the file provokes is final too: its content is fixed
                entry["status"] = f"bad file: {type(exc).__name__}"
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
            mine = entry.get("forecast") if entry and entry["status"] == "ok" else None
            try:
                result = scoring.score_week(mine, baseline, truth, eligible)
            except Exception:
                result = scoring.score_week(None, baseline, truth, eligible)
            if result.score is not None:
                self.state["scores"].setdefault(hotkey, {})[week] = result.score
        self.state["scored"].append(week)
        return True

    # 4. weights
    def weights(self, registered: set[str] | None = None) -> dict[str, float]:
        """Miner weights. Only `registered` hotkeys share the pools, so a hotkey that left the subnet
        cannot leave its share to be renormalised onto the others."""
        keep = (lambda h: h in registered) if registered is not None else (lambda h: True)
        rolling = {h: scoring.rolling([s for _, s in sorted(ws.items())])
                   for h, ws in self.state["scores"].items() if ws and keep(h)}
        probation = {h for h, done in self.state["complete"].items() if done and h not in rolling and keep(h)}
        return scoring.weights(rolling, probation, self.chain.owner_hotkey(self.netuid))

    def push_weights(self) -> dict[int, float]:
        by_hotkey = {n.hotkey: n.uid for n in self.chain.metagraph(self.netuid)}
        w = {by_hotkey[h]: v for h, v in self.weights(set(by_hotkey)).items() if h in by_hotkey}
        total = sum(w.values())
        if total <= 0:
            return {}
        uids = sorted(w)
        values = [w[u] / total for u in uids]
        self.chain.set_weights(self.signer, self.netuid, uids, values)
        hotkey_of = {uid: h for h, uid in by_hotkey.items()}
        # Plain types whatever the SDK hands back (a numpy or SCALE integer would stop the state file saving).
        weights = {str(hotkey_of[u]): {"uid": int(u), "weight": round(float(v), 6)} for u, v in zip(uids, values)}
        # Kept for the public dashboard. A new record only when the weights change, so an hourly run
        # that sets the same weights leaves the state file as it was.
        if self.state.get("weights_set", {}).get("weights") != weights:
            self.state["weights_set"] = {"since": getattr(self, "_now", None) or time.time(), "weights": weights}
        return dict(zip(uids, values))

    def tick(self, now: float | None = None) -> dict:
        """One scheduled run: collect, open, score and set weights. Returns what it did.

        A failure in one step (a chain read timing out, say) is recorded in report["errors"] and the
        run goes on; state is saved after every step.
        """
        now = time.time() if now is None else now
        self._now = now
        self._fetch_end = time.monotonic() + FETCH_BUDGET_SECONDS
        open_week = weeks.current_week(dt_from(now))
        self._read_errors = []
        report = {"collected": [], "scored": [], "errors": []}
        for back in range(LOOKBACK_WEEKS, -1, -1):  # closed weeks first: their files decide scores
            week = weeks.shift(open_week, -back)
            try:
                self.collect(week)
                published = self.labels.published_before(weeks.cutoff(week).timestamp())
                base_week = weeks.baseline_week(week, published)
                self.open(week, now, self.labels.label(base_week, now) if base_week else None)
                report["collected"].append(week)
            except Exception as exc:
                report["errors"].append(f"collect {week}: {type(exc).__name__}: {exc}")
            self.save()
        report["errors"] += self._read_errors
        for back in range(0, SCORE_LOOKBACK_WEEKS + 1):
            week = weeks.shift(open_week, -back)
            try:
                if self.score(week, now):
                    report["scored"].append(week)
            except Exception as exc:
                report["errors"].append(f"score {week}: {type(exc).__name__}: {exc}")
        self.save()
        try:
            report["weights"] = self.push_weights()
        except Exception as exc:
            if _too_soon(exc):  # another run set them minutes ago; they stand until the next run
                report["weights_skipped"] = str(exc)[:300]
            else:
                report["errors"].append(f"weights: {type(exc).__name__}: {exc}")
        self.save()
        return report


def _too_soon(exc: Exception) -> bool:
    """The chain refused weights only because this validator set them under 100 blocks ago (the SDK says
    "the rate limit is 100 blocks"; the runtime's own name is SettingWeightsTooFast)."""
    text = str(exc).lower()  # not any "rate limit": a busy node saying so means the weights were NOT set
    return ("last set" in text and "rate limit" in text) or "settingweightstoofast" in text.replace("_", "")


def _revealed_key(revealed: list, week: str, file_cid: str) -> bytes | None:
    """The file key from the chain's reveal history, matched by week and CID. A reveal anywhere in the
    retry window counts, so drand or chain lag never costs an honest miner: the file was fixed by the
    on-time CID, so a late key can only choose between being scored and the -1 for withholding, and
    -1 is already the floor."""
    for _, text in revealed or []:
        if not isinstance(text, str):
            continue
        start = text.find("nck1 ")
        if start < 0:
            continue
        try:
            parsed = seal.parse_key_commitment(text[start:])
        except Exception:
            continue
        if parsed["week"] == week and parsed["cid"] == file_cid:
            return parsed["key"]
    return None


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
