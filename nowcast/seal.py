"""Sealing a forecast so nobody can copy it before the deadline and its miner cannot withhold it after.

1. The forecast file is encrypted with a fresh random key (AES-256-GCM). The associated data binds
   the ciphertext to the subnet, week and hotkey, so it cannot be reused under another name.
2. The ciphertext is addressed by its content (an IPFS CIDv1, raw codec, SHA-256), so anyone can
   fetch it from any copy and check it is the committed file.
3. The CID is committed on chain in the clear before the deadline, so validators can fetch and keep
   every file during the window. The file key is committed in a timelocked commitment set to the
   first drand round after the deadline; the chain decrypts it at that round. There is no reveal
   step for the miner, so a forecast cannot be held back.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"NCF1"
KEY_BYTES = 32
NONCE_BYTES = 12
CID_RE = re.compile(r"^b[a-z2-7]{58}$")


class SealError(Exception):
    """A sealed file or commitment is malformed or does not open: every target scores -1."""


def aad(netuid: int, week: str, hotkey: str) -> bytes:
    return f"afriradar-nowcast|{netuid}|{week}|{hotkey}".encode("utf-8")


def seal(plaintext: bytes, associated: bytes, key: bytes | None = None) -> tuple[bytes, bytes]:
    """(ciphertext file, key). A fresh random key unless one is given (tests only)."""
    key = key or os.urandom(KEY_BYTES)
    nonce = os.urandom(NONCE_BYTES)
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, plaintext, associated), key


def open_sealed(blob: bytes, key: bytes, associated: bytes) -> bytes:
    if len(key) != KEY_BYTES or not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + NONCE_BYTES + 16:
        raise SealError("not a sealed forecast file")
    nonce = blob[len(MAGIC):len(MAGIC) + NONCE_BYTES]
    try:
        return AESGCM(key).decrypt(nonce, blob[len(MAGIC) + NONCE_BYTES:], associated)
    except InvalidTag:
        raise SealError("file does not open with the revealed key for this subnet, week and hotkey") from None


def cid(blob: bytes) -> str:
    """IPFS CIDv1 (raw codec, sha2-256) in base32, the form IPFS gateways accept: 'bafkrei...'."""
    digest = hashlib.sha256(blob).digest()
    raw = bytes([0x01, 0x55, 0x12, 0x20]) + digest
    return "b" + base64.b32encode(raw).decode("ascii").lower().rstrip("=")


def check_cid(blob: bytes, expected: str) -> None:
    if cid(blob) != expected:
        raise SealError("fetched file does not match the committed CID")


# On-chain commitments. Each week uses its own pair of channels from a four-week ring, so a miner's
# next commitment never overwrites one validators may still need to read.
#   file channel (public at once):         "nc1 <week> <cid> <url>"   (url may be empty)
#   key channel (timelocked by the chain): "nck1 <week> <cid> <file key, base64url>"
# The chain itself decrypts the key channel at the reveal round, so no miner action is needed.

RING_WEEKS = 4
FILE_CHANNEL_BASE = 10
KEY_CHANNEL_BASE = 11
MANIFEST_CHANNEL_BASE = 20
EPOCH_WEEK = "2025-01-03"
MAX_COMMITMENT_BYTES = 512


def week_index(week: str) -> int:
    import datetime as _dt
    return (_dt.date.fromisoformat(week) - _dt.date.fromisoformat(EPOCH_WEEK)).days // 7


def file_channel(week: str) -> int:
    return FILE_CHANNEL_BASE + 2 * (week_index(week) % RING_WEEKS)


def key_channel(week: str) -> int:
    return KEY_CHANNEL_BASE + 2 * (week_index(week) % RING_WEEKS)


def manifest_channel(week: str) -> int:
    return MANIFEST_CHANNEL_BASE + week_index(week) % RING_WEEKS


def file_commitment(week: str, file_cid: str, url: str = "") -> str:
    if " " in url:
        raise SealError("url may not contain spaces")
    text = f"nc1 {week} {file_cid} {url}".rstrip()
    if len(text.encode("utf-8")) > MAX_COMMITMENT_BYTES:
        raise SealError("file commitment over 512 bytes")
    return text


def key_commitment(week: str, file_cid: str, key: bytes) -> str:
    return f"nck1 {week} {file_cid} " + base64.urlsafe_b64encode(key).decode("ascii").rstrip("=")


def _week_ok(week: str) -> bool:
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", week))


def parse_file_commitment(text: str) -> dict:
    parts = (text or "").split(" ")
    if len(parts) not in (3, 4) or parts[0] != "nc1" or not _week_ok(parts[1]) or not CID_RE.fullmatch(parts[2]):
        raise SealError("not a nowcast file commitment")
    return {"week": parts[1], "cid": parts[2], "url": parts[3] if len(parts) == 4 else ""}


def parse_key_commitment(text: str) -> dict:
    parts = (text or "").split(" ")
    if len(parts) != 4 or parts[0] != "nck1" or not _week_ok(parts[1]) or not CID_RE.fullmatch(parts[2]):
        raise SealError("not a nowcast key commitment")
    try:
        key = base64.urlsafe_b64decode(parts[3] + "=" * (-len(parts[3]) % 4))
    except (ValueError, TypeError):
        raise SealError("file key is not base64") from None
    if len(key) != KEY_BYTES:
        raise SealError("file key has the wrong length")
    return {"week": parts[1], "cid": parts[2], "key": key}
