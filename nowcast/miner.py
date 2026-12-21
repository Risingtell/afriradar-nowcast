"""The reference miner: forecast every fund, seal the file, commit it before the Friday cutoff.

    targets = miner.forecast(history, week)      # or bring your own model
    miner.submit(chain, signer, hotkey, netuid, week, targets, store)

`history` is {week: {fund key: {"size", "yield"}}} as published so far (data/labels.json, or labels
you build from SEC's files yourself). Better information beats the reference model: that is the point.
"""
from __future__ import annotations

import time

from . import forecast as forecast_file
from . import models, seal, weeks


MODELS = ("reference", "baseline")  # baseline: resubmit the last published figures (skill exactly 0)


def forecast(history: dict[str, dict[str, dict]], week: str, model: str = "reference") -> dict[str, dict]:
    base = weeks.baseline_week(week, set(history))
    if base is None:
        raise ValueError("no published week before the target week")
    if model == "reference":
        return models.reference(history, base, week)
    if model == "baseline":
        return models.baseline(history, base)
    raise ValueError(f"unknown model {model!r}; choose from {', '.join(MODELS)}")


def submit(chain, signer, hotkey: str, netuid: int, week: str, targets: dict[str, dict], store, now: float | None = None) -> dict:
    """Seal and commit a forecast for `week`. `store.put(blob, cid)` returns a public URL (or "")."""
    now = time.time() if now is None else now
    if now >= weeks.cutoff(week).timestamp():
        raise ValueError(f"the window for {week} has closed")
    plaintext = forecast_file.make(netuid, week, hotkey, targets)
    blob, key = seal.seal(plaintext, seal.aad(netuid, week, hotkey))
    file_cid = seal.cid(blob)
    url = store.put(blob, file_cid)
    reveal = weeks.reveal_round(week)
    chain.commit(signer, netuid, seal.file_channel(week), seal.file_commitment(week, file_cid, url))
    chain.commit(signer, netuid, seal.key_channel(week), seal.key_commitment(week, file_cid, key), reveal_round=reveal)
    return {"week": week, "cid": file_cid, "url": url, "reveal_round": reveal, "targets": len(targets)}
