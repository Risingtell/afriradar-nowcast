"""Adversaries we run ourselves on testnet, so the defences can be watched working on chain, not only
in tests. Each one shows one rule:

copycat  Copies another miner's sealed forecast for the week, byte for byte, before the cutoff: the
         public file record and the timelocked key, exactly as the chain stores them. At the reveal
         round the chain opens the same key in both channels, but the file was sealed to the other
         miner's hotkey (seal.aad), so it does not open under the copycat's: the week scores -1.

lazy     `python -m nowcast mine --model baseline`: resubmits the last published figures every week.
         Its skill is exactly 0, so once its first week is scored it earns nothing.

    python -m nowcast copycat --netuid 696 --wallet nowcast_copycat --target-uid 2
"""
from __future__ import annotations

import time

from . import seal, weeks

ATTEMPTS = 5
PAUSE_SECONDS = 30


def copy_forecast(chain, signer, netuid: int, week: str, target_hotkey: str, now: float | None = None,
                  attempts: int = ATTEMPTS, pause: float = PAUSE_SECONDS, sleep=time.sleep) -> dict:
    """Re-post `target_hotkey`'s sealed forecast for `week` under the signer's own hotkey.

    The target commits its file record, then its sealed key, so for a moment its key can still be the
    one for its previous file. A pair is copied only when its key record is no older than its file
    record and the file record did not change while the key was read; otherwise it waits and tries
    again.
    """
    now = time.time() if now is None else now
    if now >= weeks.cutoff(week).timestamp():
        raise ValueError(f"the window for {week} has closed")
    file_channel, key_channel = seal.file_channel(week), seal.key_channel(week)
    result = {"week": week, "target": target_hotkey, "copied": False}
    for attempt in range(attempts):
        if attempt:
            sleep(pause)
        before = chain.read_channel(netuid, target_hotkey, file_channel)
        try:
            parsed = seal.parse_file_commitment(before.data or "")
        except seal.SealError:
            return {**result, "reason": "the target has no file record in this week's channel"}
        if parsed["week"] != week:
            return {**result, "reason": f"the target's file record is for {parsed['week']}"}
        sealed = chain.read_sealed(netuid, target_hotkey, key_channel)
        if sealed is None:  # its file is out and its key may be a block or two behind
            result["reason"] = "the target has no sealed key in this week's channel"
            continue
        key_block, record = sealed
        after = chain.read_channel(netuid, target_hotkey, file_channel)
        if after.data != before.data or before.block is None or key_block < before.block:
            result["reason"] = "the target was between its two commitments"
            continue
        chain.commit(signer, netuid, file_channel, before.data)
        chain.commit_sealed(signer, netuid, key_channel, record)
        return {"week": week, "target": target_hotkey, "copied": True, "cid": parsed["cid"],
                "reveal_round": record["reveal_round"], "target_blocks": [before.block, key_block]}
    return result
