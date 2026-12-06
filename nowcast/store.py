"""Where sealed forecast files live. Storage is untrusted: every fetch is checked against the CID.

A miner puts its file anywhere public (an IPFS pin, a web server, a public Git repository) and names
that place in its file commitment. Validators fetch from the named URL or from IPFS gateways, check
the CID, and keep their own copy, so the file survives even if the miner takes it down.
"""
from __future__ import annotations

import urllib.request
from pathlib import Path

from .seal import SealError, check_cid

GATEWAYS = ("https://ipfs.io/ipfs/{cid}", "https://dweb.link/ipfs/{cid}")
MAX_FILE = 256 * 1024


class DirStore:
    """Files in a local folder, addressed file:// (tests, and a validator's own cache)."""

    def __init__(self, root: Path | str):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, blob: bytes, file_cid: str) -> str:
        path = self.root / file_cid
        path.write_bytes(blob)
        return path.resolve().as_uri()

    def has(self, file_cid: str) -> bytes | None:
        path = self.root / file_cid
        return path.read_bytes() if path.exists() else None


def fetch(file_cid: str, url: str = "", cache: DirStore | None = None, timeout: int = 30, allow_file: bool = False) -> bytes:
    """The file for a CID: from the cache, the miner's URL, then IPFS gateways. Raises SealError.

    Only http(s) links are followed unless allow_file is set (tests): a link comes from a miner.
    """
    if cache is not None:
        kept = cache.has(file_cid)
        if kept is not None:
            return kept
    schemes = ("https:", "http:", "file:") if allow_file else ("https:", "http:")
    sources = ([url] if url and url.lower().startswith(schemes) else []) + [g.format(cid=file_cid) for g in GATEWAYS]
    for source in sources:
        try:
            if source.startswith("file:"):
                from urllib.parse import unquote, urlparse
                p = urlparse(source)
                blob = Path(unquote(p.path.lstrip("/") if ":" in p.path[:3] else p.path)).read_bytes()
            else:
                req = urllib.request.Request(source, headers={"User-Agent": "AfriRadarNowcast/0.1"})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    blob = resp.read(MAX_FILE + 1)
            if len(blob) > MAX_FILE:
                continue
            check_cid(blob, file_cid)
        except (OSError, ValueError, SealError):
            continue
        if cache is not None:
            cache.put(blob, file_cid)
        return blob
    raise SealError(f"could not fetch {file_cid} from any source")
