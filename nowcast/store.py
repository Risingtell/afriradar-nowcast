"""Where sealed forecast files live. Storage is untrusted: every fetch is checked against the CID.

A miner puts its file anywhere public (an IPFS pin, a web server, a public Git repository) and names
that place in its file commitment. Validators fetch from the named URL or from IPFS gateways, check
the CID, and keep their own copy, so the file survives even if the miner takes it down.

A miner chooses the URL, so the fetcher trusts nothing about it:
- http(s) only, a well-formed host and port, no whitespace or control characters;
- the host must resolve to public IPv4 addresses only, and the connection goes to the address that
  was checked (no second lookup, so DNS rebinding cannot swap in an internal address); the lookup
  itself counts against the time limit;
- redirects are followed by hand, at most three, each hop checked the same way;
- a watchdog closes the connection at the total time limit, whether the server is dripping the
  status line, the headers, a chunk header or the body;
- a size cap.
"""
from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import threading
import time
import urllib.parse
from pathlib import Path

from .seal import SealError, check_cid

GATEWAYS = ("https://ipfs.io/ipfs/{cid}", "https://dweb.link/ipfs/{cid}")
MAX_FILE = 256 * 1024
MAX_URL = 400
MAX_REDIRECTS = 3
READ_TIMEOUT = 10    # seconds per socket operation
TOTAL_TIMEOUT = 20   # seconds per source, all hops included, however slowly the server answers
REDIRECTS = (301, 302, 303, 307, 308)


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


DENIED = frozenset(ipaddress.ip_address(a) for a in (
    "168.63.129.16",  # Azure host endpoint, reachable from GitHub's runners, yet "global"
))


def resolve_public(host: str, port: int) -> str | None:
    """One IPv4 address for `host` if every IPv4 address it resolves to is public, else None.

    IPv4 only: IPv6 has translation ranges (NAT64, 6to4, Teredo) that can wrap an internal address
    in one that looks global.
    """
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
        ips = [ipaddress.ip_address(info[4][0]) for info in infos]
    except (OSError, UnicodeError, ValueError):
        return None
    if not ips or not all(ip.is_global and not ip.is_multicast and ip not in DENIED for ip in ips):
        return None
    return str(ips[0])


def _resolve_within(host: str, port: int, seconds: float) -> str | None:
    """resolve_public, given up after `seconds`: the miner's own name server can stall the lookup."""
    box: list = []
    worker = threading.Thread(target=lambda: box.append(resolve_public(host, port)), daemon=True)
    worker.start()
    worker.join(max(0.0, seconds))
    if not box:
        raise TimeoutError("name lookup too slow")
    return box[0]


def _tls_context() -> ssl.SSLContext:
    return ssl.create_default_context()


class _Pinned(http.client.HTTPConnection):
    """An HTTP connection to an address already checked, whatever the host name now resolves to.

    `live` holds the socket in use for the watchdog. http.client clears `sock` when a response
    will close the connection (HTTP/1.0, "Connection: close"), while the response goes on reading
    that same socket.
    """

    def __init__(self, host: str, port: int, ip: str, timeout: float, deadline: float):
        super().__init__(host, port, timeout=timeout)
        self.ip = ip
        self.deadline = deadline
        self.killed = False
        self.live = None

    def _watch(self, sock):
        self.sock = self.live = sock
        if self.killed:  # the watchdog fired before it could see this socket
            sock.close()
            raise TimeoutError("source too slow")
        return sock

    def _open_socket(self) -> socket.socket:
        remaining = max(0.01, self.deadline - time.monotonic())
        sock = socket.create_connection((self.ip, self.port), min(self.timeout, remaining))
        sock.settimeout(self.timeout)
        return self._watch(sock)

    def connect(self):
        self._open_socket()


class _PinnedTLS(_Pinned):
    default_port = http.client.HTTPS_PORT

    def connect(self):
        raw = self._open_socket()
        # The TLS socket takes over the connection before the handshake: hand it to the watchdog
        # first, so a handshake that runs past the deadline is cut off like any other read.
        tls = self._watch(_tls_context().wrap_socket(raw, server_hostname=self.host, do_handshake_on_connect=False))
        tls.do_handshake()
        if self.killed:
            raise TimeoutError("source too slow")


def _kill(conn: _Pinned) -> None:
    conn.killed = True
    for sock in {id(s): s for s in (conn.live, conn.sock) if s is not None}.values():
        for close in (lambda: sock.shutdown(socket.SHUT_RDWR), sock.close):
            try:
                close()
            except OSError:
                pass


def _get(url: str) -> bytes:
    deadline = time.monotonic() + TOTAL_TIMEOUT
    for _ in range(MAX_REDIRECTS + 1):
        if not safe_url(url):
            raise ValueError("refused URL")
        if time.monotonic() >= deadline:
            raise TimeoutError("source too slow")
        parts = urllib.parse.urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        ip = _resolve_within(parts.hostname, port, deadline - time.monotonic())
        if ip is None:
            raise ValueError("host is not a public address")
        conn = (_PinnedTLS if parts.scheme == "https" else _Pinned)(parts.hostname, port, ip, READ_TIMEOUT, deadline)
        timer = threading.Timer(max(0.0, deadline - time.monotonic()), _kill, args=(conn,))
        timer.daemon = True
        timer.start()
        try:
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            conn.request("GET", path, headers={"User-Agent": "AfriRadarNowcast/0.1", "Accept-Encoding": "identity"})
            resp = conn.getresponse()
            if resp.status in REDIRECTS:
                location = resp.getheader("Location")
                if not location:
                    raise ValueError("redirect without a location")
                url = urllib.parse.urljoin(url, location)
                continue
            if resp.status != 200:
                raise ValueError(f"HTTP {resp.status}")
            length = resp.getheader("Content-Length") or ""
            if length.isdigit() and int(length) > MAX_FILE:
                raise ValueError("file too large")
            chunks, size = [], 0
            while True:
                chunk = resp.read1(16384)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_FILE:
                    raise ValueError("file too large")
                chunks.append(chunk)
            if conn.killed or time.monotonic() > deadline:
                raise TimeoutError("source too slow")
            return b"".join(chunks)
        finally:
            timer.cancel()
            conn.close()
    raise ValueError("too many redirects")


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
