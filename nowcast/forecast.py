"""The forecast file a miner seals each week.

A forecast is canonical JSON naming the subnet, the week and the miner's hotkey, so a file cannot be
replayed under another hotkey or week. Each target carries a size (naira) and a week-to-date yield
(a fraction: 0.18 is 18%). A value that is missing or not a sane number counts as a missing target,
which scores -1; the rest of the file still counts.
"""
from __future__ import annotations

import json
import math

FORMAT = 1
MAX_BYTES = 64 * 1024
MAX_TARGETS = 1000
YIELD_RANGE = (-0.5, 1.0)
SIZE_RANGE = (1.0, 1e15)     # naira; the largest fund holds about 2e12
SIZE_DECIMALS = 2            # the file's precision: sizes to the kobo
YIELD_DECIMALS = 6           # yields to 0.0001 percentage points


class ForecastError(Exception):
    """The file is not a forecast for this subnet, week and hotkey: every target scores -1."""


def make(netuid: int, week: str, hotkey: str, targets: dict[str, dict]) -> bytes:
    clean = {}
    for key, value in targets.items():
        entry = {}
        if value.get("size") is not None:
            entry["size"] = round(float(value["size"]), SIZE_DECIMALS)
        if value.get("yield") is not None:
            entry["yield"] = round(float(value["yield"]), YIELD_DECIMALS)
        clean[key] = entry
    doc = {"format": FORMAT, "netuid": netuid, "week": week, "hotkey": hotkey, "targets": clean}
    blob = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(blob) > MAX_BYTES:
        raise ForecastError(f"forecast is {len(blob)} bytes, over the {MAX_BYTES} limit")
    return blob


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except (OverflowError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _size(value) -> float | None:
    value = _number(value)
    return value if value is not None and SIZE_RANGE[0] <= value <= SIZE_RANGE[1] else None


def _yield(value) -> float | None:
    value = _number(value)
    return value if value is not None and YIELD_RANGE[0] < value < YIELD_RANGE[1] else None


def parse(blob: bytes, *, netuid: int, week: str, hotkey: str) -> dict[str, dict]:
    """{fund key: {"size": float | None, "yield": float | None}}. Raises ForecastError."""
    if len(blob) > MAX_BYTES:
        raise ForecastError("forecast file too large")
    try:
        doc = json.loads(blob.decode("utf-8"))
    except (ValueError, RecursionError) as exc:  # bad UTF-8 or JSON, a 5000-digit number, deep nesting
        raise ForecastError(f"not JSON: {type(exc).__name__}") from None
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise ForecastError("unknown forecast format")
    if doc.get("netuid") != netuid or doc.get("week") != week or doc.get("hotkey") != hotkey:
        raise ForecastError("forecast names another subnet, week or hotkey")
    targets = doc.get("targets")
    if not isinstance(targets, dict) or len(targets) > MAX_TARGETS:
        raise ForecastError("targets missing or too many")
    out = {}
    for key, value in targets.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            continue
        out[key] = {"size": _size(value.get("size")), "yield": _yield(value.get("yield"))}
    return out
