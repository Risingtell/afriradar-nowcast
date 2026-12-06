"""The archive of weekly labels used by replay mode and by the reference miner.

`build` reads every archived SEC report (each one checked against its recorded SHA-256), parses it
with the shipped parser and keeps the money market targets. A week SEC never published on its own
(it skipped 31 October 2025) is recovered from the next report's previous-week columns, with the
same checks, or left out.

Usage:
    python -m nowcast.dataset build --sources <sources.json> --root <folder the paths are relative to>
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from . import labels, sec
from .weeks import shift

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "labels.json"


def build(sources_path: Path, root: Path) -> dict:
    entries = [e for e in json.loads(sources_path.read_text(encoding="utf-8")) if e.get("status") == "ok" and not e.get("superseded")]
    entries.sort(key=lambda e: (e["as_of"], sec.doc_id(e["url"])))
    weeks: dict[str, dict] = {}
    names: dict[str, str] = {}
    files: list[tuple[str, Path, dict]] = []
    for entry in entries:
        path = root / entry["file"]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != entry["sha256"]:
            raise ValueError(f"{path} does not match its recorded SHA-256")
        label = labels.from_file(path, entry["url"])
        files.append((label["week"], path, entry))
        _keep(weeks, names, label, recovered=False)

    # Recover a skipped week from the following report's previous-week block.
    ordered = sorted(weeks)
    for week, path, entry in files:
        missing = shift(week, -1)
        if missing in weeks or missing < ordered[0]:
            continue
        try:
            label = labels.from_file(path, entry["url"], previous=True)
        except sec.ParseError:
            continue
        if label["week"] == missing:
            _keep(weeks, names, label, recovered=True)

    return {
        "parser": labels.parser_version(),
        "category": labels.CATEGORY,
        "weeks": {w: weeks[w] for w in sorted(weeks)},
        "names": dict(sorted(names.items())),
    }


def _keep(weeks: dict, names: dict, label: dict, *, recovered: bool) -> None:
    funds = {}
    for key, value in label["funds"].items():
        funds[key] = [value["size"], value["yield"]]
        names[key] = value["name"]
    weeks[label["week"]] = {
        "sec_sha256": label["manifest"]["sec_sha256"],
        "label_sha256": label["manifest"]["label_sha256"],
        "source_url": label["source_url"],
        "recovered": recovered,
        "funds": funds,
    }


def load(path: Path = DEFAULT_PATH) -> dict[str, dict[str, dict]]:
    """{week: {fund key: {"size", "yield"}}} from a built archive."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {
        week: {k: {"size": v[0], "yield": v[1]} for k, v in body["funds"].items()}
        for week, body in data["weeks"].items()
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nowcast.dataset")
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="parse archived SEC reports into data/labels.json")
    b.add_argument("--sources", type=Path, required=True)
    b.add_argument("--root", type=Path, required=True)
    b.add_argument("--out", type=Path, default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    data = build(args.sources, args.root)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    weeks = data["weeks"]
    recovered = [w for w, b in weeks.items() if b["recovered"]]
    print(f"{len(weeks)} weeks, {min(weeks)} to {max(weeks)}, {len(data['names'])} funds ever; recovered {recovered or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
