"""Command line: `python -m nowcast <command>`. Chain commands need the `chain` extra (Linux or macOS).

    mine       seal this week's forecast and commit it (reference model unless --model or --forecast)
    validate   one validator run: collect, open, score, set weights
    publish    owner: add new SEC weeks to the archive and commit their manifests
    status     what every miner has committed for a week (read only)
    verify     re-derive an archived week's label from SEC's own file
    copycat    test adversary: re-post another miner's sealed forecast for this week (scores -1)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from . import adversary, dataset, live, miner, seal, store, weeks
from .validator import Validator

ROOT = Path(__file__).resolve().parent.parent


class UrlStore(store.DirStore):
    """Sealed files written to a folder that is published at `url_base` (a static site or a Git branch)."""

    def __init__(self, root: Path, url_base: str):
        super().__init__(root)
        self.url_base = url_base.rstrip("/") + "/"

    def put(self, blob: bytes, file_cid: str) -> str:
        super().put(blob, file_cid)
        return self.url_base + file_cid


def _chain(args):
    from .chain import BittensorChain
    return BittensorChain(args.network)


def _wallet(args):
    from bittensor.wallet import Wallet
    w = Wallet(name=args.wallet, hotkey=args.hotkey, path=args.wallet_path)
    return w, w.hotkey.ss58_address  # the hotkey file itself; a *pub.txt file is not required


def _now() -> float:
    return dt.datetime.now(dt.timezone.utc).timestamp()


def cmd_mine(args) -> int:
    chain = _chain(args)
    wallet, hotkey = _wallet(args)
    week = args.week or weeks.current_week(dt.datetime.now(dt.timezone.utc))
    if args.forecast:
        targets = json.loads(Path(args.forecast).read_text(encoding="utf-8"))
    else:
        targets = miner.forecast(dataset.load(args.labels), week, args.model)
    result = miner.submit(chain, wallet, hotkey, args.netuid, week, targets, UrlStore(args.files_dir, args.url_base))
    print(json.dumps({**result, "model": "file" if args.forecast else args.model}))
    return 0


def cmd_copycat(args) -> int:
    chain = _chain(args)
    wallet, hotkey = _wallet(args)
    week = args.week or weeks.current_week(dt.datetime.now(dt.timezone.utc))
    by_uid = {n.uid: n.hotkey for n in chain.metagraph(args.netuid)}
    target = by_uid.get(args.target_uid)
    if target is None:
        raise SystemExit(f"no neuron with uid {args.target_uid} on subnet {args.netuid}")
    if target == hotkey:
        raise SystemExit("the target is this wallet's own hotkey")
    result = adversary.copy_forecast(chain, wallet, args.netuid, week, target)
    print(json.dumps({**result, "target_uid": args.target_uid}))
    return 0 if result["copied"] else 1  # a run with nothing to copy shows red: the target missed its own run


def cmd_validate(args) -> int:
    chain = _chain(args)
    wallet, hotkey = _wallet(args)
    archive = json.loads(Path(args.labels).read_text(encoding="utf-8"))
    v = Validator(chain, wallet, hotkey, args.netuid, args.state, args.cache, labels=None)
    report = live.validator_run(v, archive, args.launch_week, _now())
    print(json.dumps(report, default=str))
    return 1 if report["errors"] else 0  # the scheduled run shows red when a step failed


def cmd_publish(args) -> int:
    chain = _chain(args)
    wallet, hotkey = _wallet(args)
    print(json.dumps({"committed": live.publish(chain, wallet, hotkey, args.netuid, Path(args.labels), Path(args.sources), args.launch_week)}))
    return 0


def cmd_status(args) -> int:
    chain = _chain(args)
    week = args.week or weeks.current_week(dt.datetime.now(dt.timezone.utc))
    print(f"week {week}: cutoff {weeks.cutoff(week).isoformat()}, reveal round {weeks.reveal_round(week)}")
    for n in chain.metagraph(args.netuid):
        f = chain.read_channel(args.netuid, n.hotkey, seal.file_channel(week))
        k = chain.read_channel(args.netuid, n.hotkey, seal.key_channel(week))
        key_state = "sealed" if k.reveal_round else ("revealed" if k.revealed else "none")
        print(f"uid {n.uid:3d} {n.hotkey[:12]}  file: {f.data or '-'}  key: {key_state}")
    return 0


def cmd_verify(args) -> int:
    archive = json.loads(Path(args.labels).read_text(encoding="utf-8"))
    week = args.week or max(archive["weeks"])
    print(week, live.verify_week(archive, week))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="nowcast", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def chain_args(sp, wallet=True):
        sp.add_argument("--network", default="test")
        sp.add_argument("--netuid", type=int, required=True)
        if wallet:
            sp.add_argument("--wallet", required=True)
            sp.add_argument("--hotkey", default="default")
            sp.add_argument("--wallet-path", default="~/.bittensor/wallets")

    m = sub.add_parser("mine"); chain_args(m)
    m.add_argument("--labels", default=str(ROOT / "data" / "labels.json"))
    m.add_argument("--model", choices=miner.MODELS, default="reference",
                   help="reference (the shipped model) or baseline (resubmit the last published figures)")
    m.add_argument("--forecast", help="JSON {fund key: {size, yield}} from your own model")
    m.add_argument("--week")
    m.add_argument("--files-dir", required=True, help="folder that is published at --url-base")
    m.add_argument("--url-base", required=True)
    m.set_defaults(func=cmd_mine)

    v = sub.add_parser("validate"); chain_args(v)
    v.add_argument("--labels", default=str(ROOT / "data" / "labels.json"))
    v.add_argument("--state", default=str(ROOT / "data" / "validator" / "state.json"))
    v.add_argument("--cache", default=str(ROOT / "data" / "validator" / "files"))
    v.add_argument("--launch-week", default=live.LAUNCH_WEEK)
    v.set_defaults(func=cmd_validate)

    o = sub.add_parser("publish"); chain_args(o)
    o.add_argument("--labels", default=str(ROOT / "data" / "labels.json"))
    o.add_argument("--sources", default=str(ROOT / "data" / "sources.json"))
    o.add_argument("--launch-week", default=live.LAUNCH_WEEK)
    o.set_defaults(func=cmd_publish)

    s = sub.add_parser("status"); chain_args(s, wallet=False)
    s.add_argument("--week")
    s.set_defaults(func=cmd_status)

    r = sub.add_parser("verify")
    r.add_argument("--labels", default=str(ROOT / "data" / "labels.json"))
    r.add_argument("--week")
    r.set_defaults(func=cmd_verify)

    c = sub.add_parser("copycat"); chain_args(c)
    c.add_argument("--target-uid", type=int, required=True, help="the miner whose sealed forecast is copied")
    c.add_argument("--week")
    c.set_defaults(func=cmd_copycat)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
