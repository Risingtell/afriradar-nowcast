"""Where sealed forecast files live. Storage is untrusted: every fetch is checked against the CID.

A miner puts its file anywhere public (an IPFS pin, a web server, a public Git repository) and names
that place in its file commitment. Validators fetch from the named URL or from IPFS gateways, check
the CID, and keep their own copy, so the file survives even if the miner takes it down.

A miner chooses the URL, so the fetcher trusts nothing about it: http(s) only, a well-formed host and
port, public addresses only (checked again on every redirect), a size cap and a total time limit.
"""
from __future__ import annotations

import ipaddress
import socket
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .seal import SealError, check_cid

GATEWAYS = ("https://ipfs.io/ipfs/{cid}", "https://dweb.link/ipfs/{cid}")
MAX_FILE = 256 * 1024
MAX_URL = 400
READ_TIMEOUT = 10    # seconds per socket operation
TOTAL_TIMEOUT = 20   # seconds per source, however slowly the server drips bytes


class FetchError(SealError):
    """No source served the committed file this time. Worth retrying later, unlike a bad file."""


def safe_url(url: str) -> bool:
    """A well-formed http(s) URL with a host, a valid port and no whitespace or control characters."""
    if not url or len(url) > MAX_URL or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        parts.port  # raises ValueError on a bad port
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def public_host(host: str) -> bool:
    """Every address the host resolves to is a public one (no loopback, private or link-local)."""
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError, ValueError):
        return False
    try:
        return bool(infos) and all(ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)
    except ValueError:
        return False


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not (safe_url(newurl) and public_host(urllib.parse.urlsplit(newurl).hostname)):
            return None  # refused: urllib raises HTTPError for the 3xx
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_CheckedRedirect)


def _get(url: str) -> bytes:
    if not (safe_url(url) and public_host(urllib.parse.urlsplit(url).hostname)):
        raise ValueError("refused URL")
    end = time.monotonic() + TOTAL_TIMEOUT
    req = urllib.request.Request(url, headers={"User-Agent": "AfriRadarNowcast/0.1"})
    chunks, size = [], 0
    with _OPENER.open(req, timeout=READ_TIMEOUT) as resp:
        # read1 returns whatever has arrived; read(n) would wait for all n bytes, so a server dripping
        # one byte at a time could hold it for hours without ever tripping the per-read timeout.
        read = getattr(resp, "read1", None) or resp.read
        while True:
            if time.monotonic() > end:
                raise TimeoutError("source too slow")
            chunk = read(16384)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_FILE:
                raise ValueError("file too large")
            chunks.append(chunk)
    return b"".join(chunks)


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


def _read_file_url(url: str) -> bytes:
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
    return Path(path.lstrip("/") if ":" in path[:3] else path).read_bytes()


def fetch(file_cid: str, url: str = "", cache: DirStore | None = None, allow_file: bool = False) -> bytes:
    """The file for a CID: from the cache, the miner's URL, then IPFS gateways. Raises FetchError.

    file:// links are followed only when allow_file is set (tests): a link comes from a miner.
    """
    if cache is not None:
        kept = cache.has(file_cid)
        if kept is not None:
            return kept
    sources = ([url] if url else []) + [g.format(cid=file_cid) for g in GATEWAYS]
    for source in sources:
        try:
            if source.lower().startswith("file:"):
                if not allow_file:
                    continue
                blob = _read_file_url(source)
            else:
                blob = _get(source)
            if len(blob) > MAX_FILE:
                continue
            check_cid(blob, file_cid)
        except Exception:  # any failure of an untrusted source means: try the next one
            continue
        if cache is not None:
            cache.put(blob, file_cid)
        return blob
    raise FetchError(f"could not fetch {file_cid} from any source")
