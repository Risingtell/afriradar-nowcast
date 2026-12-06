"""Hostile miners, flaky sources and operator slips: none of them may stop a validator or wrongly
cost an honest miner. One test per finding of the independent review (6 Dec 2026)."""
import json
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
from pathlib import Path

from nowcast import dataset, forecast, live, miner, seal, store, weeks
from nowcast.chain import FakeChain
from nowcast.validator import ArchiveLabels, Validator

ROOT = Path(__file__).resolve().parent.parent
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
    def test_malformed_and_internal_urls_are_refused_without_raising(self):
        for url in ("http://x:abc/f", "http://example.com/a\nb", "ftp://example.com/f", "http:///nohost",
                    "http://127.0.0.1/f", "http://10.0.0.1/f", "http://169.254.169.254/latest", "http://[::1]/f"):
            self.assertFalse(store.safe_url(url) and store.public_host(urllib.parse.urlsplit(url).hostname), url)
            with self.assertRaises(store.FetchError):
                store.fetch(seal.cid(b"x"), url)


    def serve(self, handler):
        """A local HTTP server; the fetcher's public-address guard is lifted for this test only."""
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(5)
        def loop():
            while True:
                try:
                    conn, _ = sock.accept()
                except OSError:
                    return
                threading.Thread(target=handler, args=(conn,), daemon=True).start()
        threading.Thread(target=loop, daemon=True).start()
        saved = (store.public_host, store.TOTAL_TIMEOUT, store.READ_TIMEOUT)
        store.public_host, store.TOTAL_TIMEOUT, store.READ_TIMEOUT = (lambda host: True), 2, 2
        def restore():
            store.public_host, store.TOTAL_TIMEOUT, store.READ_TIMEOUT = saved
            sock.close()
        self.addCleanup(restore)
        return f"http://127.0.0.1:{sock.getsockname()[1]}/f"

    def test_a_dripping_server_is_cut_off_at_the_total_limit(self):
        def drip(conn):
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
            try:
                for _ in range(100):
                    conn.sendall(b"x")
                    time.sleep(0.3)
            except OSError:
                pass
        url = self.serve(drip)
        start = time.monotonic()
        with self.assertRaises(store.FetchError):
            store.fetch(seal.cid(b"x"), url)
        self.assertLess(time.monotonic() - start, 5)

    def test_a_normal_download_returns_the_whole_file(self):
        blob = bytes(range(256)) * 300  # 76.8 KB, several packets
        def ok(conn):
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(blob) + blob)
            conn.close()
        self.assertEqual(store.fetch(seal.cid(blob), self.serve(ok)), blob)


class ForecastTest(Base):
    def doc(self, targets_json: str) -> bytes:
        return ('{"format":1,"netuid":5,"week":"%s","hotkey":"h","targets":%s}' % (WEEK, targets_json)).encode()

    def test_hostile_numbers_and_nesting(self):
        out = forecast.parse(self.doc('{"a":{"size":%s,"yield":0.1}}' % ("9" * 400)), netuid=5, week=WEEK, hotkey="h")
        self.assertIsNone(out["a"]["size"])
        out = forecast.parse(self.doc('{"a":{"size":5e-324,"yield":0.1}}'), netuid=5, week=WEEK, hotkey="h")
        self.assertIsNone(out["a"]["size"])
        for bad in ('{"a":{"size":%s}}' % ("9" * 5000), '{"a":%s1%s}' % ("[" * 100000, "]" * 100000)):
            with self.assertRaises(forecast.ForecastError):
                forecast.parse(self.doc(bad), netuid=5, week=WEEK, hotkey="h")


class ValidatorTest(Base):
    def run_weeks(self, chain, attack):
        """Three weeks: the honest miner submits, `attack(week)` does its worst; ticks run each week."""
        v_reports = []
        for i in range(3):
            week = weeks.shift(WEEK, i)
            deadline = weeks.cutoff(week).timestamp()
            chain.advance_to(deadline - 1800)
            self.honest(chain, week, deadline - 1800)
            attack(chain, week)
            chain.advance_to(deadline + 900)
            v_reports.append(self.validator(chain).tick(now=deadline + 900))
        end = weeks.cutoff(weeks.shift(WEEK, 4)).timestamp()  # labels for the first weeks are out
        chain.advance_to(end)
        v_reports.append(self.validator(chain).tick(now=end))
        return self.validator(chain), v_reports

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

    def test_hotkeys_that_left_do_not_inflate_the_probation_pool(self):
        chain = self.chain()
        v = self.validator(chain)
        v.state["scores"] = {"gone": {WEEK: 0.9}, "attacker": {WEEK: 0.05}}
        v.state["complete"] = {"honest": [WEEK]}
        weights = v.push_weights()
        uid = {n.hotkey: n.uid for n in chain.neurons}
        self.assertAlmostEqual(weights[uid["honest"]], 0.05)    # probation share, not inflated by "gone"
        self.assertAlmostEqual(weights[uid["attacker"]], 0.95)  # the only registered skilled miner


class PublishTest(Base):
    def test_bad_links_are_recorded_and_retried_and_never_re_date_a_week(self):
        fixture = ROOT / "tests" / "fixtures" / "sec-2026-10-23.xlsx"
        good = "https://sec.gov.ng/documents/1520/NAV_23rd_October_2026.XLSX"
        gone = "https://sec.gov.ng/documents/1519/Missing.XLSX"
        html = "https://sec.gov.ng/documents/1521/Page.XLSX"

        class FlakySec:
            def year_pages(self):
                return {2026: "y"}
            def report_urls(self, _):
                return [gone, good, html]
            def doc_id(self, url):
                return int(url.split("/")[4])
            def download(self, url):
                import hashlib
                if url == gone:
                    raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
                body = fixture.read_bytes() if url == good else b"<html>not a workbook</html>"
                return body, hashlib.sha256(body).hexdigest(), "2026-10-27T10:00:00+00:00"

        archive = json.loads((ROOT / "data" / "labels.json").read_text(encoding="utf-8"))
        archive["weeks"] = {w: b for w, b in archive["weeks"].items() if w < "2026-10-23"}
        a, s = self.dir / "labels.json", self.dir / "sources.json"
        a.write_text(json.dumps(archive), encoding="utf-8")
        chain = FakeChain(NETUID, genesis=weeks.cutoff("2026-10-23").timestamp())

        self.assertEqual(live.publish(chain, "owner-hotkey", NETUID, a, s, "2026-10-16", source=FlakySec()), ["2026-10-23"])
        block = chain.read_channel(NETUID, "owner-hotkey", seal.manifest_channel("2026-10-23")).block
        sources = {e["url"]: e for e in json.loads(s.read_text(encoding="utf-8"))}
        self.assertEqual((sources[gone]["status"], sources[gone]["attempts"]), ("fetch-error", 1))
        self.assertEqual(sources[html]["status"], "error")
        self.assertIn("2026-10-23", json.loads(a.read_text(encoding="utf-8"))["weeks"])

        chain.advance_to(chain.block_time(chain.block()) + 86400)
        self.assertEqual(live.publish(chain, "owner-hotkey", NETUID, a, s, "2026-10-16", source=FlakySec()), [])
        self.assertEqual(chain.read_channel(NETUID, "owner-hotkey", seal.manifest_channel("2026-10-23")).block, block)
        sources = {e["url"]: e for e in json.loads(s.read_text(encoding="utf-8"))}
        self.assertEqual(sources[gone]["attempts"], 2)

    def test_launch_week_is_an_archive_week(self):
        archive = json.loads((ROOT / "data" / "labels.json").read_text(encoding="utf-8"))
        self.assertIn(live.LAUNCH_WEEK, archive["weeks"])


if __name__ == "__main__":
    unittest.main()
