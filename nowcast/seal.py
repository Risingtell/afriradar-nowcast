"""Sealing a forecast so nobody can copy it before the deadline and its miner cannot withhold it after.

1. The forecast file is encrypted with a fresh random key (AES-256-GCM). The associated data binds
   the ciphertext to the subnet, week and hotkey, so it cannot be reused under another name.
2. The ciphertext is addressed by its content (an IPFS CIDv1, raw codec, SHA-256), so anyone can
   fetch it from any copy and check it is the committed file.
3. The file key is sealed with drand timelock encryption to the first round after the deadline and
   committed on chain next to the CID. Once that round is published, anyone can open every file.
   There is no reveal step for the miner.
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


# The on-chain commitment, public from the moment it is made:
#   nc1:<week>:<cid>:<reveal round>:<sealed key, base64url>
# The sealed key is the drand timelock ciphertext of the 32-byte file key.

def commitment_text(week: str, file_cid: str, reveal_round: int, sealed_key: bytes) -> str:
    sealed = base64.urlsafe_b64encode(sealed_key).decode("ascii").rstrip("=")
    return f"nc1:{week}:{file_cid}:{reveal_round}:{sealed}"


def parse_commitment(text: str) -> dict:
    parts = (text or "").split(":")
    if len(parts) != 5 or parts[0] != "nc1":
        raise SealError("not a nowcast commitment")
    _, week, file_cid, round_text, sealed = parts
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", week) or not CID_RE.fullmatch(file_cid) or not round_text.isdigit():
        raise SealError("malformed nowcast commitment")
    try:
        sealed_key = base64.urlsafe_b64decode(sealed + "=" * (-len(sealed) % 4))
    except (ValueError, TypeError):
        raise SealError("sealed key is not base64") from None
    return {"week": week, "cid": file_cid, "reveal_round": int(round_text), "sealed_key": sealed_key}
