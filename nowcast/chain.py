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

    def read_sealed(self, netuid: int, hotkey: str, channel: int) -> tuple[int, dict] | None:
        """(commit block, record) of a sealed record still waiting for its round. The record stands for
        the ciphertext as stored: commit_sealed posts it again unchanged."""
        entry = self.sealed.get((hotkey, channel))
        if entry is None:
            return None
        text, reveal_round, at = entry
        return at, {"plaintext": text, "reveal_round": reveal_round}

    def commit_sealed(self, hotkey: str, netuid: int, channel: int, record: dict) -> None:
        self.commit(hotkey, netuid, channel, record["plaintext"], reveal_round=record["reveal_round"])

    def set_weights(self, hotkey: str, netuid: int, uids: list[int], values: list[float]) -> None:
        self._reveal_due(self.height + 1)
        self.height += 1
        self.weights[hotkey] = dict(zip(uids, values))


class BittensorChain:
    """The same interface over the Bittensor SDK (v11). `wallet` arguments are bittensor Wallet objects.

    Checked against the live runtimes on 6 Dec 2026 (testnet spec 499, mainnet spec 498): both have
    Commitments.set_commitment_to, ChannelCommitmentOf and ChannelRevealedCommitments, so channel
    commitments and chain-side timelock reveals work on either network.
    """

    def __init__(self, network: str = "test"):
        import bittensor as bt  # imported here so the rest of the package runs without it

        self.bt = bt
        self.sub = bt.Subtensor(network)
        self._times: dict[int, float] = {}

    def block(self) -> int:
        return int(self.sub.block)

    def block_time(self, block: int) -> float:
        """The block's own timestamp (its Timestamp.set inherent), not an estimate."""
        if block not in self._times:
            info = self.sub.block_info(block)
            if info is None:
                raise RuntimeError(f"block {block} not found")
            self._times[block] = info.timestamp.timestamp()
        return self._times[block]

    def metagraph(self, netuid: int) -> list[Neuron]:
        return [Neuron(n.uid, n.hotkey, n.validator_permit) for n in self.sub.read("neurons", netuid=netuid)]

    def owner_hotkey(self, netuid: int) -> str:
        return str(self.sub.query(self.bt.storage.SubtensorModule.SubnetOwnerHotkey, [netuid]))

    def commit(self, wallet, netuid: int, channel: int, data: str, reveal_round: int | None = None) -> None:
        intent = self.bt.SetChannelCommitment(netuid=netuid, channel=channel, data=data, reveal_round=reveal_round)
        result = self.sub.execute(intent, wallet)
        if not result.success:
            raise RuntimeError(f"commitment failed: {result.error}")

    def read_channel(self, netuid: int, hotkey: str, channel: int) -> Channel:
        # Read from storage, not through the SDK's "channel_commitment" read: SDK 11.3.8 raises on every
        # plain record over 128 bytes (its transport returns the text, its decoder expects hex).
        key = [netuid, hotkey, channel]  # mechanism 0: the storage index is the netuid
        items = self.bt.storage.Commitments
        return channel_from_storage(self.sub.query(items.ChannelCommitmentOf, key),
                                    self.sub.query(items.ChannelRevealedCommitments, key))

    def read_sealed(self, netuid: int, hotkey: str, channel: int) -> tuple[int, dict] | None:
        """(block, record) of the channel's sealed record exactly as the chain stores it (ciphertext and
        drand round), or None when the channel holds no sealed record."""
        return sealed_from_storage(self.sub.query(self.bt.storage.Commitments.ChannelCommitmentOf, [netuid, hotkey, channel]))

    def commit_sealed(self, wallet, netuid: int, channel: int, record: dict) -> None:
        """Post a stored sealed record under the wallet's hotkey, its ciphertext unchanged."""
        intent = _replay_intent()(netuid=netuid, channel=channel, encrypted=record["encrypted"].hex(),
                                  reveal_round=record["reveal_round"])
        result = self.sub.execute(intent, wallet)
        if not result.success:
            raise RuntimeError(f"commitment failed: {result.error}")

    def set_weights(self, wallet, netuid: int, uids: list[int], values: list[float]) -> None:
        result = self.sub.execute(self.bt.SetWeights(netuid=netuid, uids=uids, weights=values), wallet)
        if not result.success:
            raise RuntimeError(f"set_weights failed: {result.error}")


def _text(value) -> str:
    """Bytes as the transport renders them (text when they are UTF-8, else 0x-hex) back to text. The
    content is whatever a miner chose to commit, so this never raises."""
    if isinstance(value, str):
        if not value.startswith("0x"):
            return value
        try:
            value = bytes.fromhex(value[2:])
        except ValueError:
            return value
    if isinstance(value, (list, tuple)):
        try:
            value = bytes(value)
        except (TypeError, ValueError):
            return ""
    return bytes(value).decode("utf-8", "replace") if isinstance(value, (bytes, bytearray)) else ""


def channel_from_storage(record, reveals) -> Channel:
    """A Channel from the raw ChannelCommitmentOf and ChannelRevealedCommitments values."""
    record = record if isinstance(record, dict) else {}
    fields = list((record.get("info") or {}).get("fields") or [])
    block = int(record.get("block") or 0) or None
    sealed_round = _timelock_round(fields)
    data = None
    if block is not None and sealed_round is None:
        data = "".join(_text(value) for entry in fields if isinstance(entry, dict)
                       for variant, value in entry.items() if variant.startswith("Raw") or variant == "BigRaw")
    return Channel(block, data, sealed_round, [(int(at), _text(text)) for text, at in reveals or []])


def _timelock_field(fields: list) -> dict | None:
    """The active record's sealed (TimelockEncrypted) field, if it has one."""
    for entry in fields or []:
        items = entry.items() if isinstance(entry, dict) else [tuple(entry)] if isinstance(entry, (list, tuple)) and len(entry) == 2 else []
        for variant, value in items:
            if variant == "TimelockEncrypted" and isinstance(value, dict):
                return value
    return None


def _timelock_round(fields: list) -> int | None:
    """The reveal round of a sealed (TimelockEncrypted) field, if the active record has one."""
    value = _timelock_field(fields)
    return int(value["reveal_round"]) if value is not None else None


def _raw_bytes(value) -> bytes:
    """Bytes as the transport renders them (text when they are UTF-8, else 0x-hex, or a list of ints)."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, (list, tuple)):
        return bytes(value)
    if isinstance(value, str):
        if value.startswith("0x"):
            try:
                return bytes.fromhex(value[2:])
            except ValueError:
                pass
        return value.encode("utf-8")
    raise TypeError(f"cannot read {type(value).__name__} as bytes")


def sealed_from_storage(record) -> tuple[int, dict] | None:
    """(block, {"encrypted": bytes, "reveal_round": int}) from a raw ChannelCommitmentOf value, or None."""
    record = record if isinstance(record, dict) else {}
    block = int(record.get("block") or 0) or None
    value = _timelock_field(list((record.get("info") or {}).get("fields") or []))
    if block is None or value is None:
        return None
    return block, {"encrypted": _raw_bytes(value["encrypted"]), "reveal_round": int(value["reveal_round"])}


_REPLAY_INTENT = None


def _replay_intent():
    """SetChannelCommitment that sends a stored timelock ciphertext as it is instead of encrypting new
    data: the same chain call (Commitments.set_commitment_to), signed the same way, by the coldkey."""
    global _REPLAY_INTENT
    if _REPLAY_INTENT is None:
        from dataclasses import dataclass as _dataclass

        from bittensor._generated import calls
        from bittensor.intents.base import BuiltCall
        from bittensor.intents.commitments import SetChannelCommitment

        @_dataclass
        class ReplayChannelCommitment(SetChannelCommitment):
            encrypted: str = ""  # the stored ciphertext, hex

            async def build(self, substrate, wallet):
                info = {"fields": [{"TimelockEncrypted": {"encrypted": bytes.fromhex(self.encrypted),
                                                          "reveal_round": int(self.reveal_round)}}]}
                call = await substrate.compose(calls.Call("Commitments", "set_commitment_to", {
                    "netuid": self.netuid,
                    "mecid": self.mechid,
                    "channel": self.channel,
                    "hotkey": self.hotkey_address(wallet, self.hotkey_ss58),
                    "info": info,
                    "max_burn": self.max_burn_tao.rao,
                }))
                return BuiltCall(call, {"reveal_round": int(self.reveal_round)})

        _REPLAY_INTENT = ReplayChannelCommitment
    return _REPLAY_INTENT
