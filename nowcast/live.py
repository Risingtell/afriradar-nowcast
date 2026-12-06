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
LAUNCH_WEEK = "2026-11-20"  # the archive's last week at launch; every later week is dated by its manifest
FETCH_RETRIES = 14  # weekday runs: about three weeks of retries for a link that fails or serves junk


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


def publish(chain, signer, signer_hotkey: str, netuid: int, archive_path: Path, sources_path: Path,
            launch_week: str = LAUNCH_WEEK, source=sec) -> list[str]:
    """The owner's job: add new SEC weeks to the archive, then make sure each recent week's manifest
    is on chain. Returns the weeks whose manifest it committed.

    Each report is handled on its own: a download that fails, or a response that is not a report (a
    maintenance page, say), is retried on later runs up to FETCH_RETRIES times. The archive is written
    before any commitment, and a manifest already in its slot is never committed again, so a week keeps
    the date of its first manifest. A week that arrives late is still taken while no newer week shares
    its manifest slot.
    """
    owner = chain.owner_hotkey(netuid)
    if signer_hotkey != owner:
        raise RuntimeError(f"the signing hotkey {signer_hotkey} is not the subnet owner hotkey {owner}: "
                           "validators read manifests from the owner hotkey only")
    archive = json.loads(archive_path.read_text(encoding="utf-8"))
    sources = json.loads(sources_path.read_text(encoding="utf-8")) if sources_path.exists() else []
    by_url = {e["url"]: e for e in sources}
    pages = source.year_pages()
    urls = {u for year in sorted(pages)[-2:] for u in source.report_urls(pages[year])}
    for url in sorted(urls, key=lambda u: (source.doc_id(u), u)):
        entry = by_url.get(url)
        if entry and not (entry.get("status") in ("fetch-error", "error") and entry.get("attempts", 0) < FETCH_RETRIES):
            continue
        attempts = (entry or {}).get("attempts", 0) + 1
        try:
            body, sha, when = source.download(url)
        except Exception as exc:
            by_url[url] = {"url": url, "status": "fetch-error", "attempts": attempts, "error": f"{type(exc).__name__}: {exc}"[:200]}
            continue
        record = {"url": url, "sha256": sha, "fetched_at": when}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "report.xlsx"
                path.write_bytes(body)
                label = labels.from_file(path, url)
        except Exception as exc:  # not a report this parser can read (an HTML page, a damaged file, a new layout)
            by_url[url] = {**record, "status": "error", "attempts": attempts, "error": f"{type(exc).__name__}: {exc}"[:200]}
            continue
        by_url[url] = {**record, "status": "ok", "as_of": label["as_of"]}
        week = label["week"]
        if week in archive["weeks"]:
            continue  # a resend or a correction of a week already public: the first file stands
        if week <= launch_week or week < weeks.shift(max(archive["weeks"]), -(seal.RING_WEEKS - 1)):
            continue  # the frozen launch archive, or too old: a newer week already holds its manifest slot
        dataset._keep(archive["weeks"], archive["names"], label, recovered=False)
        archive["weeks"][week]["parser"] = label["manifest"]["parser"]
    archive["weeks"] = dict(sorted(archive["weeks"].items()))
    archive["names"] = dict(sorted(archive["names"].items()))
    archive_path.write_text(json.dumps(archive, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    sources_path.write_text(json.dumps(list(by_url.values()), indent=1), encoding="utf-8")

    committed = []
    newest = max(archive["weeks"])
    for week in sorted(archive["weeks"]):
        if week <= launch_week or week < weeks.shift(newest, -(seal.RING_WEEKS - 1)):
            continue  # only weeks whose slot no newer week shares
        body = archive["weeks"][week]
        text = labels.manifest_text({"week": week, "sec_sha256": body["sec_sha256"],
                                     "parser": body.get("parser", archive["parser"]), "label_sha256": body["label_sha256"]})
        current = chain.read_channel(netuid, owner, seal.manifest_channel(week)).data
        if current == text:
            continue
        held = parse_manifest(current) if current else None
        if held and held["week"] > week:
            continue  # the slot already carries a newer week
        chain.commit(signer, netuid, seal.manifest_channel(week), text)
        committed.append(week)
    return committed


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
