"""Hostile miners, flaky sources and operator slips: none of them may stop a validator or wrongly
cost an honest miner. Written for the findings of three independent reviews (6 Dec 2026); each test
was checked to fail with its fix reverted."""
import hashlib
import json
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path

import nowcast.validator as validator_module
from nowcast import dataset, forecast, labels, live, miner, seal, store, weeks
from nowcast.chain import FakeChain
from nowcast.validator import ArchiveLabels, Validator

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
NETUID = 5
WEEK = "2026-09-04"


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.history = dataset.load(ROOT / "data" / "labels.json")
        cls.saved_gateways = store.GATEWAYS
        store.GATEWAYS = ()

    @classmethod
    def tearDownClass(cls):
        store.GATEWAYS = cls.saved_gateways

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.files = store.DirStore(self.dir / "files")
        self.state = self.dir / "state.json"

    def tearDown(self):
        self.tmp.cleanup()

    def patch(self, obj, name, value):
        saved = getattr(obj, name)
        setattr(obj, name, value)
        self.addCleanup(setattr, obj, name, saved)

    def chain(self, cls=FakeChain):
        c = cls(NETUID, genesis=weeks.cutoff(WEEK).timestamp() - 3 * 86400)
        for h in ("honest", "attacker"):
            c.register(h)
        c.register("validator", validator=True)
        return c

    def validator(self, chain):
        return Validator(chain, "validator", "validator", NETUID, self.state, self.dir / "cache",
                         ArchiveLabels(self.history), allow_file_urls=True)

    def honest(self, chain, week, now):
        seen = {w: self.history[w] for w in ArchiveLabels(self.history).published_before(now)}
        return miner.submit(chain, "honest", "honest", NETUID, week, miner.forecast(seen, week), self.files, now=now)

    def sealed_raw(self, chain, hotkey, week, plaintext: bytes, url=None):
        blob, key = seal.seal(plaintext, seal.aad(NETUID, week, hotkey))
        file_cid = seal.cid(blob)
        link = self.files.put(blob, file_cid) if url is None else url
        chain.commit(hotkey, NETUID, seal.file_channel(week), f"nc1 {week} {file_cid} {link}".rstrip())
        chain.commit(hotkey, NETUID, seal.key_channel(week), seal.key_commitment(week, file_cid, key),
                     reveal_round=weeks.reveal_round(week))
        return file_cid


class StoreTest(Base):
    def serve(self, handler, public=("public.test",)):
        """A local HTTP server. Host names in `public` resolve to it as if they were public; anything
        else goes through the real check, so 127.0.0.1 itself stays refused."""
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(8)
        seen = []

        def loop():
            while True:
                try:
                    conn, _ = sock.accept()
                except OSError:
                    return
                threading.Thread(target=self._handle, args=(handler, conn, seen), daemon=True).start()

        threading.Thread(target=loop, daemon=True).start()
        real = store.resolve_public if not hasattr(self, "_real_resolve") else self._real_resolve
        self._real_resolve = real
        names = set(public)
        self.patch(store, "resolve_public", lambda host, port: "127.0.0.1" if host in names else real(host, port))
        self.patch(store, "TOTAL_TIMEOUT", 2)
        self.patch(store, "READ_TIMEOUT", 2)
        self.addCleanup(sock.close)
        return sock.getsockname()[1], seen

    @staticmethod
    def _handle(handler, conn, seen):
        try:
            request = conn.recv(65536)
            seen.append(request.split(b"\r\n", 1)[0])
            handler(conn)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def drip(conn, data: bytes, pause: float = 0.3):
        for i in range(len(data)):
            conn.sendall(data[i:i + 1])
            time.sleep(pause)

    def assert_cut_off(self, url):
        start = time.monotonic()
        with self.assertRaises(store.FetchError):
            store.fetch(seal.cid(b"x"), url)
        self.assertLess(time.monotonic() - start, 4)

    def test_malformed_urls_are_refused_without_raising(self):
        for url in ("http://x:abc/f", "http://example.com/a\nb", "ftp://example.com/f", "http:///nohost", "x" * 500):
            self.assertFalse(store.safe_url(url), url)
            with self.assertRaises(store.FetchError):
                store.fetch(seal.cid(b"x"), url)

    def test_internal_addresses_are_never_contacted(self):
        port, seen = self.serve(lambda conn: conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\nx"), public=())
        for host in ("127.0.0.1", "localhost"):
            with self.assertRaises(store.FetchError):
                store.fetch(seal.cid(b"x"), f"http://{host}:{port}/f")
        self.assertEqual(seen, [])
        for ip in ("10.0.0.1", "169.254.169.254", "192.168.1.1", "100.64.0.1", "168.63.129.16", "224.0.0.1"):
            self.assertIsNone(store.resolve_public(ip, 80), ip)

    def test_redirects_are_checked_hop_by_hop(self):
        blob = b"NCF1" + b"\1" * 40
        inner, inner_seen = self.serve(lambda conn: conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\nx"))
        good, _ = self.serve(lambda conn: conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(blob) + blob))
        to_inner, _ = self.serve(lambda conn: conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:%d/admin\r\nContent-Length: 0\r\n\r\n" % inner))
        to_good, _ = self.serve(lambda conn: conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: http://public.test:%d/f\r\nContent-Length: 0\r\n\r\n" % good))
        with self.assertRaises(store.FetchError):
            store.fetch(seal.cid(blob), f"http://public.test:{to_inner}/f")
        self.assertEqual(inner_seen, [])  # the internal hop was refused, not requested
        self.assertEqual(store.fetch(seal.cid(blob), f"http://public.test:{to_good}/f"), blob)

    def test_the_connection_goes_to_the_checked_address(self):
        # "rebind.invalid" does not resolve at all: the download can only work if the connection uses
        # the address the check returned instead of looking the name up again.
        blob = b"NCF1" + b"\2" * 40
        port, seen = self.serve(lambda conn: conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(blob) + blob),
                                public=("rebind.invalid",))
        self.assertEqual(store.fetch(seal.cid(blob), f"http://rebind.invalid:{port}/f"), blob)
        self.assertEqual(len(seen), 1)

    def test_a_bad_status_line_is_a_fetch_error(self):
        port, _ = self.serve(lambda conn: conn.sendall(b"garbage\r\n\r\n"))
        with self.assertRaises(store.FetchError):
            store.fetch(seal.cid(b"x"), f"http://public.test:{port}/f")

    def test_dripping_body_headers_or_chunk_header_are_cut_off(self):
        # HTTP/1.0 and "Connection: close": http.client drops conn.sock while the body still streams
        old, _ = self.serve(lambda c: (c.sendall(b"HTTP/1.0 200 OK\r\n\r\n"), self.drip(c, b"x" * 100)))
        self.assert_cut_off(f"http://public.test:{old}/f")
        closing, _ = self.serve(lambda c: (c.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 100000\r\n\r\n"),
                                           self.drip(c, b"x" * 100)))
        self.assert_cut_off(f"http://public.test:{closing}/f")
        body, _ = self.serve(lambda c: (c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n"), self.drip(c, b"x" * 100)))
        self.assert_cut_off(f"http://public.test:{body}/f")
        headers, _ = self.serve(lambda c: self.drip(c, b"HTTP/1.1 200 OK\r\nX-Slow: " + b"a" * 200 + b"\r\n\r\n"))
        self.assert_cut_off(f"http://public.test:{headers}/f")
        chunked, _ = self.serve(lambda c: (c.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"), self.drip(c, b"0" * 100)))
        self.assert_cut_off(f"http://public.test:{chunked}/f")

    def test_a_slow_tls_handshake_does_not_escape_the_time_limit(self):
        # A server with a valid certificate stalls the handshake past the limit, then drips the body.
        import datetime as dt
        import ssl
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "slow.test")])
        now = dt.datetime.now(dt.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(1).not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("slow.test")]), critical=False)
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                .sign(key, hashes.SHA256()))
        (self.dir / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        (self.dir / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                           serialization.NoEncryption()))
        server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_ctx.load_cert_chain(self.dir / "c.pem", self.dir / "k.pem")
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        self.addCleanup(listener.close)

        def slow_then_drip():
            try:
                conn, _ = listener.accept()
                time.sleep(2.5)  # past the 2 s limit, inside the 3 s per-read timeout
                tls = server_ctx.wrap_socket(conn, server_side=True)
                tls.recv(65536)
                tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
                self.drip(tls, b"x" * 30)
            except OSError:
                pass

        threading.Thread(target=slow_then_drip, daemon=True).start()
        self.patch(store, "_tls_context", lambda: ssl.create_default_context(cafile=str(self.dir / "c.pem")))
        self.patch(store, "resolve_public", lambda host, port: "127.0.0.1")
        self.patch(store, "TOTAL_TIMEOUT", 2)
        self.patch(store, "READ_TIMEOUT", 3)
        self.assert_cut_off(f"https://slow.test:{listener.getsockname()[1]}/f")

    def test_a_stalling_name_lookup_is_cut_off(self):
        def stall(host, port):
            time.sleep(6)
            return "127.0.0.1"
        self.patch(store, "resolve_public", stall)
        self.patch(store, "TOTAL_TIMEOUT", 2)
        self.assert_cut_off("http://slow-dns.test/f")

    def test_a_normal_download_returns_the_whole_file(self):
        blob = bytes(range(256)) * 300  # 76.8 KB, several packets
        port, _ = self.serve(lambda conn: conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(blob) + blob))
        self.assertEqual(store.fetch(seal.cid(blob), f"http://public.test:{port}/f"), blob)


class ForecastTest(Base):
    def doc(self, targets_json: str) -> bytes:
        return ('{"format":1,"netuid":5,"week":"%s","hotkey":"h","targets":%s}' % (WEEK, targets_json)).encode()

    def test_hostile_numbers(self):
        out = forecast.parse(self.doc('{"a":{"size":%s,"yield":0.1}}' % ("9" * 400)), netuid=5, week=WEEK, hotkey="h")
        self.assertIsNone(out["a"]["size"])
        out = forecast.parse(self.doc('{"a":{"size":5e-324,"yield":0.1}}'), netuid=5, week=WEEK, hotkey="h")
        self.assertIsNone(out["a"]["size"])
        with self.assertRaises(forecast.ForecastError):
            forecast.parse(self.doc('{"a":{"size":%s}}' % ("9" * 5000)), netuid=5, week=WEEK, hotkey="h")

    def test_deep_nesting_inside_the_size_limit(self):
        blob = self.doc('{"a":%s1%s}' % ("[" * 30000, "]" * 30000))
        self.assertLess(len(blob), forecast.MAX_BYTES)  # reaches json.loads, not the size check
        # Windows Python hits its recursion limit (RecursionError, turned into ForecastError); Linux
        # Python 3.14 parses it and the nested list is simply not a target. Either way, nothing escapes.
        try:
            out = forecast.parse(blob, netuid=5, week=WEEK, hotkey="h")
        except forecast.ForecastError:
            return
        self.assertEqual(out, {})


class ValidatorTest(Base):
    def run_weeks(self, chain, attack):
        """Three weeks: the honest miner submits, `attack(week)` does its worst; ticks run each week."""
        reports = []
        for i in range(3):
            week = weeks.shift(WEEK, i)
            deadline = weeks.cutoff(week).timestamp()
            chain.advance_to(deadline - 1800)
            self.honest(chain, week, deadline - 1800)
            attack(chain, week)
            chain.advance_to(deadline + 900)
            reports.append(self.validator(chain).tick(now=deadline + 900))
        end = weeks.cutoff(weeks.shift(WEEK, 4)).timestamp()  # labels for the first weeks are out
        chain.advance_to(end)
        reports.append(self.validator(chain).tick(now=end))
        return self.validator(chain), reports

    def test_hostile_url_cannot_stop_the_validator(self):
        chain = self.chain()
        def attack(c, week):
            self.sealed_raw(c, "attacker", week, forecast.make(NETUID, week, "attacker", {}), url="http://x:abc/f")
        v, reports = self.run_weeks(chain, attack)
        self.assertTrue(all(not r["errors"] for r in reports), reports)
        self.assertIn(WEEK, v.state["scored"])
        self.assertIn("honest", v.state["scores"])
        self.assertTrue(chain.weights.get("validator"))

    def test_hostile_numbers_cannot_stop_scoring(self):
        chain = self.chain()
        def attack(c, week):
            targets = {k: {"size": 5e-324, "yield": 0.1} for k in self.history["2026-08-21"]}
            doc = {"format": 1, "netuid": NETUID, "week": week, "hotkey": "attacker", "targets": targets}
            self.sealed_raw(c, "attacker", week, json.dumps(doc).encode())
        v, reports = self.run_weeks(chain, attack)
        self.assertTrue(all(not r["errors"] for r in reports), reports)
        self.assertLess(v.state["scores"]["attacker"][WEEK], -0.9)  # every size -1; plausible yields earn a little back

    def test_a_briefly_unreachable_file_is_retried(self):
        chain = self.chain()
        deadline = weeks.cutoff(WEEK).timestamp()
        chain.advance_to(deadline - 60)
        sent = self.honest(chain, WEEK, deadline - 60)  # after the last mid-window run: nothing cached
        path = self.files.root / sent["cid"]
        hidden = path.with_suffix(".away")
        path.rename(hidden)
        chain.advance_to(deadline + 900)
        self.validator(chain).tick(now=deadline + 900)
        self.assertEqual(self.validator(chain).state["entries"][WEEK]["honest"]["status"], "pending")
        hidden.rename(path)
        chain.advance_to(deadline + 4 * 3600)
        self.validator(chain).tick(now=deadline + 4 * 3600)
        self.assertEqual(self.validator(chain).state["entries"][WEEK]["honest"]["status"], "ok")

    def test_a_spent_budget_never_decides_anything(self):
        self.patch(validator_module, "FETCH_BUDGET_SECONDS", -1)
        chain = self.chain()
        deadline = weeks.cutoff(WEEK).timestamp()
        chain.advance_to(deadline - 60)
        sent = self.honest(chain, WEEK, deadline - 60)
        for later in (900, 27 * 3600, 30 * 3600):
            chain.advance_to(deadline + later)
            self.validator(chain).tick(now=deadline + later)
        entry = self.validator(chain).state["entries"][WEEK]["honest"]
        self.assertEqual(entry["status"], "pending")      # never tried, so never "file not found"
        self.assertNotIn("attempts", entry)
        self.assertIsNone(store.DirStore(self.dir / "cache").has(sent["cid"]))

    def test_one_failed_try_after_a_long_outage_is_not_final(self):
        chain = self.chain()
        deadline = weeks.cutoff(WEEK).timestamp()
        chain.advance_to(deadline - 60)
        sent = self.honest(chain, WEEK, deadline - 60)
        path = self.files.root / sent["cid"]
        path.rename(path.with_suffix(".away"))
        chain.advance_to(deadline + 27 * 3600)  # the validator was down for the first day
        self.validator(chain).tick(now=deadline + 27 * 3600)
        entry = self.validator(chain).state["entries"][WEEK]["honest"]
        self.assertEqual((entry["status"], entry["attempts"]), ("pending", 1))
        chain.advance_to(deadline + 30 * 3600)
        self.validator(chain).tick(now=deadline + 30 * 3600)
        self.assertEqual(self.validator(chain).state["entries"][WEEK]["honest"]["status"], "file not found")

    def test_failures_inside_the_window_do_not_count_towards_file_not_found(self):
        chain = self.chain()
        deadline = weeks.cutoff(WEEK).timestamp()
        chain.advance_to(deadline - 8 * 3600)
        sent = self.honest(chain, WEEK, deadline - 8 * 3600)
        path = self.files.root / sent["cid"]
        path.rename(path.with_suffix(".away"))
        for t in (deadline - 27000, deadline - 3600):  # two window runs, 6.5 h apart, both fail
            chain.advance_to(t)
            self.validator(chain).tick(now=t)
        self.assertEqual(self.validator(chain).state["entries"][WEEK]["honest"]["attempts"], 2)
        chain.advance_to(deadline + 27 * 3600)  # then the validator was down for the first day
        self.validator(chain).tick(now=deadline + 27 * 3600)
        self.assertEqual(self.validator(chain).state["entries"][WEEK]["honest"]["status"], "pending")

    def test_closed_weeks_are_processed_before_the_open_week(self):
        chain = self.chain()
        now = weeks.cutoff(WEEK).timestamp() + 900
        chain.advance_to(now)
        v = self.validator(chain)
        order, real = [], v.collect
        v.collect = lambda week: (order.append(week), real(week))[1]
        v.tick(now=now)
        self.assertEqual(len(order), validator_module.LOOKBACK_WEEKS + 1)
        self.assertEqual(order, sorted(order))

    def test_entries_with_fewer_failed_tries_go_first(self):
        chain = self.chain()
        deadline = weeks.cutoff(WEEK).timestamp()
        chain.advance_to(deadline - 60)
        # "attacker" comes first both by name and in the state: only the attempts order puts it last
        cids = {"attacker": self.sealed_raw(chain, "attacker", WEEK, forecast.make(NETUID, WEEK, "attacker", {})),
                "honest": self.honest(chain, WEEK, deadline - 60)["cid"]}
        chain.advance_to(deadline + 900)
        v = self.validator(chain)
        v.state["entries"][WEEK] = {h: {"cid": c, "url": "", "block": 1, "status": "pending"} for h, c in cids.items()}
        v.state["entries"][WEEK]["attacker"]["attempts"] = 5
        order = []
        def recorder(file_cid, url="", cache=None, allow_file=False):
            order.append(file_cid)
            raise store.FetchError("down")
        self.patch(store, "fetch", recorder)
        v.open(WEEK, deadline + 900)
        self.assertEqual(order, [cids["honest"], cids["attacker"]])

    def test_a_recently_failed_link_is_not_fetched_again_in_the_window(self):
        chain = self.chain()
        deadline = weeks.cutoff(WEEK).timestamp()
        chain.advance_to(deadline - 7200)
        cid = self.sealed_raw(chain, "attacker", WEEK, forecast.make(NETUID, WEEK, "attacker", {}), url="http://x:abc/f")
        calls = []
        real = store.fetch
        def counting(*args, **kwargs):
            calls.append(args[0])
            return real(*args, **kwargs)
        self.patch(store, "fetch", counting)
        self.validator(chain).tick(now=deadline - 7000)   # first try fails
        self.validator(chain).tick(now=deadline - 3600)   # inside the backoff: not tried again
        self.assertEqual(calls, [cid])
        self.assertEqual(self.validator(chain).state["entries"][WEEK]["attacker"]["attempts"], 1)

    def test_chain_reveal_lag_does_not_cost_honest_miners(self):
        class LaggingChain(FakeChain):
            def _reveal_block(self, reveal_round, commit_block):
                return super()._reveal_block(reveal_round, commit_block) + 25  # five minutes late
        chain = self.chain(LaggingChain)
        deadline = weeks.cutoff(WEEK).timestamp()
        chain.advance_to(deadline - 1800)
        self.honest(chain, WEEK, deadline - 1800)
        chain.advance_to(deadline + 900)
        self.validator(chain).tick(now=deadline + 900)
        self.assertEqual(self.validator(chain).state["entries"][WEEK]["honest"]["status"], "ok")

    def test_a_key_not_yet_revealed_is_not_final(self):
        class SlowChain(FakeChain):
            def _reveal_block(self, reveal_round, commit_block):
                return super()._reveal_block(reveal_round, commit_block) + 150  # thirty minutes late
        chain = self.chain(SlowChain)
        deadline = weeks.cutoff(WEEK).timestamp()
        chain.advance_to(deadline - 1800)
        self.honest(chain, WEEK, deadline - 1800)
        chain.advance_to(deadline + 900)
        self.validator(chain).tick(now=deadline + 900)
        self.assertEqual(self.validator(chain).state["entries"][WEEK]["honest"]["status"], "pending")
        chain.advance_to(deadline + 3600)
        self.validator(chain).tick(now=deadline + 3600)
        self.assertEqual(self.validator(chain).state["entries"][WEEK]["honest"]["status"], "ok")

    def test_hotkeys_that_left_do_not_inflate_the_pools(self):
        chain = self.chain()
        uid = {n.hotkey: n.uid for n in chain.neurons}
        v = self.validator(chain)
        v.state["scores"] = {"gone": {WEEK: 0.9}, "attacker": {WEEK: 0.05}}
        v.state["complete"] = {"honest": [WEEK], "gone-newcomer": [WEEK]}
        weights = v.push_weights()
        self.assertAlmostEqual(weights[uid["honest"]], 0.05)    # the whole probation pool, not half of it
        self.assertAlmostEqual(weights[uid["attacker"]], 0.95)  # the only registered skilled miner


class ScriptedSec:
    """SEC's site with scripted answers per link: "gone" (404), "html" (a maintenance page served as
    the report) or a fixture path. The last answer repeats."""

    def __init__(self, plan: dict):
        self.plan = {url: list(answers) for url, answers in plan.items()}
        self.calls = []

    def year_pages(self):
        return {2026: "https://sec.gov.ng/2026-weekly-nav-for-cis/"}

    def report_urls(self, _):
        return list(self.plan)

    def doc_id(self, url):
        return int(url.split("/")[4])

    def download(self, url):
        self.calls.append(url)
        answers = self.plan[url]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if answer == "gone":
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        body = b"<html>down for maintenance</html>" if answer == "html" else Path(answer).read_bytes()
        return body, hashlib.sha256(body).hexdigest(), "2026-10-27T10:00:00+00:00"


GOOD = "https://sec.gov.ng/documents/1520/NAV_23rd_October_2026.XLSX"
GONE = "https://sec.gov.ng/documents/1519/Missing.XLSX"
PAGE = "https://sec.gov.ng/documents/1521/Page.XLSX"


class PublishTest(Base):
    def archive(self, keep) -> tuple[Path, Path]:
        data = json.loads((ROOT / "data" / "labels.json").read_text(encoding="utf-8"))
        data["weeks"] = {w: b for w, b in data["weeks"].items() if keep(w)}
        a, s = self.dir / "labels.json", self.dir / "sources.json"
        a.write_text(json.dumps(data), encoding="utf-8")
        return a, s

    def publish(self, chain, a, s, sec, launch="2026-10-16", hotkey="owner-hotkey"):
        return live.publish(chain, hotkey, hotkey, NETUID, a, s, launch, source=sec)

    def slot(self, chain, week):
        return chain.read_channel(NETUID, "owner-hotkey", seal.manifest_channel(week))

    def sources(self, s):
        return {e["url"]: e for e in json.loads(s.read_text(encoding="utf-8"))}

    def test_bad_links_are_recorded_and_retried_and_never_re_date_a_week(self):
        a, s = self.archive(lambda w: w < "2026-10-23")
        chain = FakeChain(NETUID, genesis=weeks.cutoff("2026-10-23").timestamp())
        sec = ScriptedSec({GONE: ["gone"], GOOD: [FIXTURES / "sec-2026-10-23.xlsx"], PAGE: ["html"]})
        self.assertEqual(self.publish(chain, a, s, sec), ["2026-10-23"])
        block = self.slot(chain, "2026-10-23").block
        src = self.sources(s)
        self.assertEqual((src[GONE]["status"], src[GONE]["attempts"]), ("fetch-error", 1))
        self.assertEqual((src[PAGE]["status"], src[PAGE]["attempts"]), ("error", 1))

        chain.advance_to(chain.block_time(chain.block()) + 86400)
        self.assertEqual(self.publish(chain, a, s, sec), [])
        self.assertEqual(self.slot(chain, "2026-10-23").block, block)  # never re-dated
        src = self.sources(s)
        self.assertEqual((src[GONE]["attempts"], src[PAGE]["attempts"]), (2, 2))

    def test_a_maintenance_page_is_retried_and_the_week_lands_even_after_a_newer_one(self):
        a, s = self.archive(lambda w: w < "2026-10-23")
        chain = FakeChain(NETUID, genesis=weeks.cutoff("2026-10-23").timestamp())
        sec = ScriptedSec({GOOD: ["html", FIXTURES / "sec-2026-10-23.xlsx"]})
        self.assertEqual(self.publish(chain, a, s, sec), [])
        data = json.loads(a.read_text(encoding="utf-8"))
        full = json.loads((ROOT / "data" / "labels.json").read_text(encoding="utf-8"))
        data["weeks"]["2026-10-30"] = full["weeks"]["2026-10-30"]  # a newer week arrived meanwhile
        a.write_text(json.dumps(data), encoding="utf-8")
        committed = self.publish(chain, a, s, sec)
        self.assertIn("2026-10-23", json.loads(a.read_text(encoding="utf-8"))["weeks"])
        self.assertIn("2026-10-23", committed)

    def test_retries_stop_at_the_cap(self):
        a, s = self.archive(lambda w: True)
        chain = FakeChain(NETUID, genesis=weeks.cutoff("2026-11-20").timestamp())
        sec = ScriptedSec({GONE: ["gone"]})
        for _ in range(live.FETCH_RETRIES + 3):
            self.publish(chain, a, s, sec, launch=live.LAUNCH_WEEK)
        self.assertEqual(len(sec.calls), live.FETCH_RETRIES)

    def test_only_the_owner_hotkey_may_publish(self):
        a, s = self.archive(lambda w: w < "2026-10-23")
        chain = FakeChain(NETUID, genesis=weeks.cutoff("2026-10-23").timestamp())
        with self.assertRaises(RuntimeError):
            self.publish(chain, a, s, ScriptedSec({GOOD: [FIXTURES / "sec-2026-10-23.xlsx"]}), hotkey="ops-hotkey")
        self.assertEqual(chain.channels, {})

    def test_a_week_whose_slot_a_newer_week_shares_is_never_committed(self):
        # 2026-09-25 and 2026-10-23 share a manifest slot; 2026-10-02 is missing, so 09-25 is one of
        # the archive's last four weeks but must not be committed over 10-23.
        a, s = self.archive(lambda w: w <= "2026-10-23" and w != "2026-10-02")
        chain = FakeChain(NETUID, genesis=weeks.cutoff("2026-10-23").timestamp())
        self.assertEqual(seal.manifest_channel("2026-09-25"), seal.manifest_channel("2026-10-23"))
        committed = self.publish(chain, a, s, ScriptedSec({}), launch="2026-09-18")
        self.assertEqual(committed, ["2026-10-09", "2026-10-16", "2026-10-23"])
        self.assertIn("2026-10-23", self.slot(chain, "2026-10-23").data)

    def test_a_slot_holding_a_newer_week_than_the_archive_knows_is_left_alone(self):
        a, s = self.archive(lambda w: w <= "2026-10-23")
        chain = FakeChain(NETUID, genesis=weeks.cutoff("2026-10-23").timestamp())
        newer = labels.manifest_text({"week": "2026-11-06", "sec_sha256": "a" * 64, "parser": "b" * 16, "label_sha256": "c" * 64})
        chain.commit("owner-hotkey", NETUID, seal.manifest_channel("2026-10-09"), newer)  # 11-06 shares 10-09's slot
        committed = self.publish(chain, a, s, ScriptedSec({}), launch="2026-10-02")
        self.assertNotIn("2026-10-09", committed)
        self.assertEqual(self.slot(chain, "2026-10-09").data, newer)

    def test_launch_week_is_an_archive_week(self):
        archive = json.loads((ROOT / "data" / "labels.json").read_text(encoding="utf-8"))
        self.assertIn(live.LAUNCH_WEEK, archive["weeks"])


if __name__ == "__main__":
    unittest.main()
