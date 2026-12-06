"""Ground truth: the label file for one week, built from SEC's own report, and its data manifest.

Targets are every money market fund's size (naira net asset value) and its week-to-date yield.
A value the parser had to touch (a yield typed as a whole number, a figure outside the sanity
bands) is excluded for everyone rather than rescaled.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import sec
from .weeks import friday

CATEGORY = "money-market"


def parser_version() -> str:
    """SHA-256 of the parser source, so a manifest says exactly which parser read the file."""
    return hashlib.sha256(Path(sec.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]


def funds_from_parsed(parsed: dict) -> dict[str, dict]:
    """{fund key: {"size", "yield", "name", "manager"}} for the money market section."""
    out: dict[str, dict] = {}
    for fund in parsed["funds"]:
        if fund["category"] != CATEGORY:
            continue
        nav = fund["nav_ngn"]
        wtd = fund["yield_wtd"]
        wtd_touched = any(flag.startswith("wtd_") for flag in fund["flags"])
        out[fund["key"]] = {
            "size": nav if nav is not None and nav > 0 else None,
            "yield": wtd if wtd is not None and not wtd_touched else None,
            "name": fund["name"],
            "manager": fund["manager"],
        }
    return out


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def build(parsed: dict, sec_sha256: str, source_url: str = "") -> dict:
    """The label file for the week of a parsed report, with its manifest."""
    week = friday(parsed["as_of"])
    funds = funds_from_parsed(parsed)
    if not funds:
        raise sec.ParseError("no money market funds in the report")
    body = {"week": week, "as_of": parsed["as_of"], "funds": funds}
    label_sha = hashlib.sha256(canonical(body)).hexdigest()
    return {
        **body,
        "manifest": {
            "week": week,
            "sec_sha256": sec_sha256,
            "parser": parser_version(),
            "label_sha256": label_sha,
        },
        "source_url": source_url,
    }


def from_file(path: Path | str, source_url: str = "", *, previous: bool = False) -> dict:
    data = Path(path).read_bytes()
    parsed = sec.parse_workbook(path, previous=previous)
    return build(parsed, hashlib.sha256(data).hexdigest(), source_url)


def manifest_text(manifest: dict) -> str:
    """The manifest as validators publish it on chain (short enough for one commitment)."""
    return "ncm1:{week}:{sec}:{parser}:{label}".format(
        week=manifest["week"], sec=manifest["sec_sha256"][:32], parser=manifest["parser"], label=manifest["label_sha256"][:32]
    )
