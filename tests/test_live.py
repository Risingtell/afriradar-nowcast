"""Live operation: the owner's publish job, manifests on chain, and a validator dating weeks from them."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from nowcast import labels, live, miner, seal, store, weeks
from nowcast.chain import FakeChain
from nowcast.validator import Validator

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "sec-2026-10-23.xlsx"
FIXTURE_URL = "https://sec.gov.ng/documents/1520/Net_Asset_Value_as_at_23rd_October_2026.XLSX"
NETUID = 3


class FakeSec:
    """Stands in for SEC's site: one year page listing the fixture report."""

    def __init__(self):
        self.downloads = 0

    def year_pages(self):
        return {2026: "https://sec.gov.ng/2026-weekly-nav-for-cis/"}

    def report_urls(self, year_url):
        return [FIXTURE_URL]

    def doc_id(self, url):
        return 1520

    def download(self, url):
        import hashlib
        self.downloads += 1
        body = FIXTURE.read_bytes()
        return body, hashlib.sha256(body).hexdigest(), "2026-10-27T10:00:00+00:00"


class LiveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = json.loads((ROOT / "data" / "labels.json").read_text(encoding="utf-8"))
        cls.saved_gateways = store.GATEWAYS
        store.GATEWAYS = ()

    @classmethod
    def tearDownClass(cls):
        store.GATEWAYS = cls.saved_gateways

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_publish_adds_the_week_and_commits_its_manifest(self):
        trimmed = copy.deepcopy(self.archive)
        trimmed["weeks"] = {w: b for w, b in trimmed["weeks"].items() if w < "2026-10-23"}
        archive_path, sources_path = self.dir / "labels.json", self.dir / "sources.json"
        archive_path.write_text(json.dumps(trimmed), encoding="utf-8")
        chain = FakeChain(NETUID, genesis=weeks.cutoff("2026-10-23").timestamp())
        fake = FakeSec()

        self.assertEqual(live.publish(chain, "owner-hotkey", "owner-hotkey", NETUID, archive_path, sources_path, "2026-10-16", source=fake), ["2026-10-23"])
        saved = json.loads(archive_path.read_text(encoding="utf-8"))
        body = saved["weeks"]["2026-10-23"]
        self.assertEqual(body["label_sha256"], self.archive["weeks"]["2026-10-23"]["label_sha256"])
        ch = chain.read_channel(NETUID, "owner-hotkey", seal.manifest_channel("2026-10-23"))
        m = live.parse_manifest(ch.data)
        self.assertEqual((m["week"], m["label32"], m["parser"]), ("2026-10-23", body["label_sha256"][:32], labels.parser_version()))

        # A second run finds nothing new and downloads nothing.
        self.assertEqual(live.publish(chain, "owner-hotkey", "owner-hotkey", NETUID, archive_path, sources_path, "2026-10-16", source=fake), [])
        self.assertEqual(fake.downloads, 1)

    def test_verify_week_reproduces_the_label(self):
        self.assertEqual(live.verify_week(self.archive, "2026-10-23", source=FakeSec()), "ok")

    def test_chain_labels_date_weeks_by_manifest(self):
        launch = "2026-10-09"
        chain = FakeChain(NETUID, genesis=weeks.cutoff(launch).timestamp())
        seen = {}
        cl = live.ChainLabels(chain, NETUID, self.archive, launch, seen)
        self.assertIsNotNone(cl.published_at("2026-10-09"))   # archive week
        self.assertIsNone(cl.published_at("2026-10-16"))      # no manifest yet

        body = self.archive["weeks"]["2026-10-16"]
        manifest = {"week": "2026-10-16", "sec_sha256": body["sec_sha256"], "parser": self.archive["parser"], "label_sha256": body["label_sha256"]}
        chain.advance_to(weeks.cutoff("2026-10-23").timestamp() + 3600)
        chain.commit("owner-hotkey", NETUID, seal.manifest_channel("2026-10-16"), labels.manifest_text(manifest))
        self.assertEqual(cl.refresh(), ["2026-10-16"])
        self.assertAlmostEqual(cl.published_at("2026-10-16"), chain.block_time(chain.block()), delta=1)

        # A manifest whose label hash does not match the archive is never trusted.
        bad = dict(manifest, week="2026-10-23", label_sha256="0" * 64, sec_sha256=self.archive["weeks"]["2026-10-23"]["sec_sha256"])
        chain.commit("owner-hotkey", NETUID, seal.manifest_channel("2026-10-23"), labels.manifest_text(bad))
        cl.refresh()
        self.assertIsNone(cl.published_at("2026-10-23"))

    def test_live_loop_scores_once_manifests_land(self):
        launch = "2026-09-25"
        chain = FakeChain(NETUID, genesis=weeks.cutoff(launch).timestamp())
        files = store.DirStore(self.dir / "files")
        for h in ("honest", "insider"):
            chain.register(h)
        chain.register("validator", validator=True)
        history = live.ChainLabels(chain, NETUID, self.archive, launch, {}).history
        state, cache = self.dir / "state.json", self.dir / "cache"

        def run(now):
            v = Validator(chain, "validator", "validator", NETUID, state, cache, labels=None, allow_file_urls=True)
            return live.validator_run(v, self.archive, launch, now)

        played = [weeks.shift(launch, i) for i in range(1, 5)]
        for week in played:
            deadline = weeks.cutoff(week).timestamp()
            # The owner publishes the week from two weeks back an hour before this cutoff.
            done = weeks.shift(week, -2)
            if done > launch:
                chain.advance_to(deadline - 3600)
                b = self.archive["weeks"][done]
                chain.commit("owner-hotkey", NETUID, seal.manifest_channel(done), labels.manifest_text(
                    {"week": done, "sec_sha256": b["sec_sha256"], "parser": self.archive["parser"], "label_sha256": b["label_sha256"]}))
            chain.advance_to(deadline - 1800)
            seen = {w: history[w] for w in history if w < weeks.shift(week, -1)}
            miner.submit(chain, "honest", "honest", NETUID, week, miner.forecast(seen, week), files, now=deadline - 1800)
            miner.submit(chain, "insider", "insider", NETUID, week, history[week], files, now=deadline - 1800)
            run(deadline - 600)
            chain.advance_to(deadline + 900)
            report = run(deadline + 900)

        v = Validator(chain, "validator", "validator", NETUID, state, cache, labels=None)
        self.assertEqual(sorted(v.state["scored"]), played[:2])  # labels for the last two are not out yet
        self.assertEqual(sorted(v.state["manifests"]), [weeks.shift(launch, i) for i in range(1, 3)])
        for week in played[:2]:
            self.assertGreater(v.state["scores"]["insider"][week], 0.5)
        self.assertGreater(chain.weights["validator"][2], 0.5)  # uid 2 = insider


if __name__ == "__main__":
    unittest.main()
