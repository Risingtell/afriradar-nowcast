"""Running on a real chain: the owner publishes each SEC week, validators trust a week once its manifest
is on chain.

The owner's job (`publish`) checks SEC's site, parses any new weekly report, adds the week to the label
archive and commits the week's data manifest ("ncm1:week:sec:parser:label") on a manifest channel.
The block that carries the manifest fixes when the week became public, which fixes every later week's
baseline. Anyone can check a manifest: download the SEC file it names, check its SHA-256, run the
parser it names and compare the label hash.
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from . import dataset, labels, sec, seal, weeks

MANIFEST_RE = re.compile(r"^ncm1:(\d{4}-\d{2}-\d{2}):([0-9a-f]{32}):([0-9a-f]{16}):([0-9a-f]{32})$")
ARCHIVE_LAG_WEEKS = 2  # weeks up to the launch week are taken as published two weeks after their cutoff


def parse_manifest(text: str) -> dict | None:
    m = MANIFEST_RE.match(text or "")
    return {"week": m[1], "sec32": m[2], "parser": m[3], "label32": m[4]} if m else None


class ChainLabels:
    """The label source a live validator uses.

    `archive` is the parsed data/labels.json. `seen` is the validator's own record of manifests
    ({week: {"at": unix, "label32", "sec32"}}), kept in its state file so a week stays dated after
    its manifest channel is reused.
    """

    def __init__(self, chain, netuid: int, archive: dict, launch_week: str, seen: dict):
        self.chain = chain
        self.netuid = netuid
        self.archive = archive
        self.launch_week = launch_week
        self.seen = seen
        self.history = {w: {k: {"size": v[0], "yield": v[1]} for k, v in body["funds"].items()}
                        for w, body in archive["weeks"].items()}

    def refresh(self) -> list[str]:
        """Record any manifest the owner has committed since the last run. Returns new weeks."""
        owner = self.chain.owner_hotkey(self.netuid)
        found = []
        for slot in range(seal.RING_WEEKS):
            ch = self.chain.read_channel(self.netuid, owner, seal.MANIFEST_CHANNEL_BASE + slot)
            m = parse_manifest(ch.data) if ch.data and ch.block else None
            if m is None or m["week"] in self.seen:
                continue
            self.seen[m["week"]] = {"at": self.chain.block_time(ch.block), "label32": m["label32"], "sec32": m["sec32"]}
            found.append(m["week"])
        return found

    def verified(self, week: str) -> bool:
        body, seen = self.archive["weeks"].get(week), self.seen.get(week)
        return bool(body and seen and body["label_sha256"][:32] == seen["label32"] and body["sec_sha256"][:32] == seen["sec32"])

    def published_at(self, week: str) -> float | None:
        if week not in self.history:
            return None
        if week <= self.launch_week:
            return weeks.cutoff(weeks.shift(week, ARCHIVE_LAG_WEEKS)).timestamp() - 3600
        return self.seen[week]["at"] if self.verified(week) else None

    def label(self, week: str, now: float) -> dict | None:
        at = self.published_at(week)
        return self.history[week] if at is not None and now >= at else None

    def published_before(self, moment: float) -> set[str]:
        return {w for w in self.history if (at := self.published_at(w)) is not None and at < moment}


def validator_run(validator, archive: dict, launch_week: str, now: float) -> dict:
    """One live validator run: date any new manifests, then collect, open, score and set weights."""
    validator.labels = ChainLabels(validator.chain, validator.netuid, archive, launch_week,
                                   validator.state.setdefault("manifests", {}))
    new = validator.labels.refresh()
    report = validator.tick(now)
    report["new_manifests"] = new
    return report


def publish(chain, signer, netuid: int, archive_path: Path, sources_path: Path, source=sec) -> list[str]:
    """The owner's job: add new SEC weeks to the archive and commit their manifests. Returns new weeks."""
    archive = json.loads(archive_path.read_text(encoding="utf-8"))
    sources = json.loads(sources_path.read_text(encoding="utf-8")) if sources_path.exists() else []
    known = {e["url"] for e in sources}
    pages = source.year_pages()
    urls = [u for year in sorted(pages)[-2:] for u in source.report_urls(pages[year]) if u not in known]
    published = []
    for url in sorted(urls, key=lambda u: (source.doc_id(u), u)):
        body, sha, when = source.download(url)
        entry = {"url": url, "sha256": sha, "fetched_at": when}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.xlsx"
            path.write_bytes(body)
            try:
                label = labels.from_file(path, url)
            except sec.ParseError as exc:
                sources.append({**entry, "status": "error", "error": str(exc)[:200]})
                continue
        sources.append({**entry, "status": "ok", "as_of": label["as_of"]})
        week = label["week"]
        if week in archive["weeks"] or week <= max(archive["weeks"]):
            continue  # a resend or a correction of a week already public: the first file stands
        dataset._keep(archive["weeks"], archive["names"], label, recovered=False)
        chain.commit(signer, netuid, seal.manifest_channel(week), labels.manifest_text(label["manifest"]))
        published.append(week)
    archive["weeks"] = dict(sorted(archive["weeks"].items()))
    archive["names"] = dict(sorted(archive["names"].items()))
    archive_path.write_text(json.dumps(archive, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    sources_path.write_text(json.dumps(sources, indent=1), encoding="utf-8")
    return published


def verify_week(archive: dict, week: str, source=sec) -> str:
    """Re-derive a week's label from SEC's own file. Returns 'ok' or what differs."""
    body = archive["weeks"][week]
    data, sha, _ = source.download(body["source_url"])
    if sha != body["sec_sha256"]:
        return f"SEC file changed: {sha[:16]} != {body['sec_sha256'][:16]}"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "report.xlsx"
        path.write_bytes(data)
        label = labels.from_file(path, body["source_url"], previous=body.get("recovered", False))
    if label["manifest"]["label_sha256"] != body["label_sha256"]:
        return "label differs from the archive"
    return "ok"
