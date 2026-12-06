"""The few chain operations the subnet needs, behind one small interface.

`BittensorChain` talks to a real network through the Bittensor SDK (Linux and macOS only, because
the wallet and timelock libraries ship no Windows builds). `FakeChain` keeps the same state in memory,
reveals timelocked commitments when their drand round passes, and is what the tests run on.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from . import weeks

BLOCK_SECONDS = 12


@dataclass
class Neuron:
    uid: int
    hotkey: str
    validator: bool = False
    stake: float = 0.0


@dataclass
class Channel:
    """One hotkey's commitment channel: the active record and every past chain reveal."""
    block: int | None = None          # block of the active record
    data: str | None = None           # plaintext of the active record (None while sealed)
    reveal_round: int | None = None   # drand round of a sealed record
    revealed: list[tuple[int, str]] = field(default_factory=list)  # (reveal block, plaintext)


class FakeChain:
    """An in-memory subnet. Block 0 is at `genesis` (unix seconds); each block is 12 s."""

    def __init__(self, netuid: int = 1, genesis: float | None = None, owner: str = "owner-hotkey"):
        self.netuid = netuid
        self.genesis = genesis if genesis is not None else time.time()
        self.height = 0
        self.owner = owner
        self.neurons: list[Neuron] = [Neuron(0, owner)]
        self.channels: dict[tuple[str, int], Channel] = {}
        self.sealed: dict[tuple[str, int], tuple[str, int, int]] = {}  # key -> (plaintext, round, commit block)
        self.weights: dict[str, dict[int, float]] = {}

    # time
    def block(self) -> int:
        return self.height

    def block_time(self, block: int) -> float:
        return self.genesis + block * BLOCK_SECONDS

    def advance_to(self, unix_time: float) -> None:
        target = max(self.height, int((unix_time - self.genesis) // BLOCK_SECONDS) + 1)
        self._reveal_due(target)
        self.height = target

    def _reveal_block(self, reveal_round: int, commit_block: int) -> int:
        # The first block produced once the round is out, and never the commit block itself.
        due = -(-(weeks.round_time(reveal_round) - self.genesis) // BLOCK_SECONDS)
        return max(int(due), commit_block + 1)

    def _reveal_due(self, upto: int) -> None:
        due = sorted((self._reveal_block(rnd, at), key, text) for key, (text, rnd, at) in self.sealed.items())
        for block, key, text in due:
            if block > upto:
                break
            ch = self.channels[key]
            ch.revealed.append((block, text))
            ch.block = ch.data = ch.reveal_round = None  # the chain drops the active entry after reveal
            del self.sealed[key]

    # registry
    def register(self, hotkey: str, validator: bool = False, stake: float = 0.0) -> int:
        uid = len(self.neurons)
        self.neurons.append(Neuron(uid, hotkey, validator, stake))
        return uid

    def metagraph(self, netuid: int) -> list[Neuron]:
        return list(self.neurons)

    def owner_hotkey(self, netuid: int) -> str:
        return self.owner

    # commitments
    def commit(self, hotkey: str, netuid: int, channel: int, data: str, reveal_round: int | None = None) -> None:
        if not any(n.hotkey == hotkey for n in self.neurons):
            raise ValueError("hotkey not registered")
        key = (hotkey, channel)
        ch = self.channels.setdefault(key, Channel())
        self._reveal_due(self.height + 1)
        self.height += 1  # every transaction lands in its own block
        if reveal_round is None:
            self.sealed.pop(key, None)
            ch.block, ch.data, ch.reveal_round = self.height, data, None
        else:
            self.sealed[key] = (data, reveal_round, self.height)
            ch.block, ch.data, ch.reveal_round = self.height, None, reveal_round

    def read_channel(self, netuid: int, hotkey: str, channel: int) -> Channel:
        ch = self.channels.get((hotkey, channel))
        return Channel(ch.block, ch.data, ch.reveal_round, list(ch.revealed)) if ch else Channel()

    def set_weights(self, hotkey: str, netuid: int, uids: list[int], values: list[float]) -> None:
        self._reveal_due(self.height + 1)
        self.height += 1
        self.weights[hotkey] = dict(zip(uids, values))


class BittensorChain:
    """The same interface over the Bittensor SDK. `wallet` arguments are bittensor Wallet objects."""

    def __init__(self, network: str = "test"):
        import bittensor as bt  # imported here so the rest of the package runs without it

        self.bt = bt
        self.sub = bt.Subtensor(network)

    def block(self) -> int:
        return int(self.sub.block)

    def block_time(self, block: int) -> float:
        # Estimated from the current head: exact enough to compare with a cutoff hours away.
        head = self.block()
        return time.time() - (head - block) * BLOCK_SECONDS

    def metagraph(self, netuid: int) -> list[Neuron]:
        out = []
        for n in self.sub.neurons.all(netuid=netuid):
            out.append(Neuron(int(n.uid), str(n.hotkey), bool(getattr(n, "validator_permit", False)), float(getattr(n, "stake", 0) or 0)))
        return out

    def owner_hotkey(self, netuid: int) -> str:
        return str(self.sub.read("subnet_owner_hotkey", netuid=netuid))

    def commit(self, wallet, netuid: int, channel: int, data: str, reveal_round: int | None = None) -> None:
        intent = self.bt.SetChannelCommitment(netuid=netuid, channel=channel, data=data, reveal_round=reveal_round)
        result = self.sub.execute(intent, wallet)
        if not result.success:
            raise RuntimeError(f"commitment failed: {result.error}")

    def read_channel(self, netuid: int, hotkey: str, channel: int) -> Channel:
        record = self.sub.read("channel_commitment", netuid=netuid, channel=channel, hotkey_ss58=hotkey)
        if record is None:
            return Channel()
        revealed = [(int(r.block), str(r.data)) for r in (getattr(record, "revealed", None) or [])]
        return Channel(getattr(record, "block", None), getattr(record, "data", None), getattr(record, "reveal_round", None), revealed)

    def set_weights(self, wallet, netuid: int, uids: list[int], values: list[float]) -> None:
        result = self.sub.execute(self.bt.SetWeights(netuid=netuid, uids=uids, weights=values), wallet)
        if not result.success:
            raise RuntimeError(f"set_weights failed: {result.error}")
