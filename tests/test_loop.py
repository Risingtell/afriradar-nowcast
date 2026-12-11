"""The whole weekly loop on an in-memory chain: miners seal and commit, the validator collects, opens,
scores and sets weights, over six real weeks of the label archive."""
import tempfile
import unittest
from pathlib import Path

from nowcast import dataset, miner, seal, store, weeks
from nowcast.chain import FakeChain
from nowcast.validator import ArchiveLabels, Validator

ROOT = Path(__file__).resolve().parent.parent
FIRST_WEEK = "2026-09-04"
ROUNDS = 6
NETUID = 7


class WeeklyLoopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.history = dataset.load(ROOT / "data" / "labels.json")
        cls.saved_gateways = store.GATEWAYS
        store.GATEWAYS = ()  # never touch the network in tests

    @classmethod
    def tearDownClass(cls):
        store.GATEWAYS = cls.saved_gateways

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.labels = ArchiveLabels(self.history)
        self.chain = FakeChain(NETUID, genesis=weeks.cutoff(FIRST_WEEK).timestamp() - 3 * 86400)
        self.files = store.DirStore(tmp / "miner-files")
        self.state = tmp / "validator" / "state.json"
        self.cache = tmp / "validator" / "cache"
        self.uids = {h: self.chain.register(h) for h in
                     ("honest", "insider", "withholder", "late", "wrong-round", "copycat")}
        self.uids["validator"] = self.chain.register("validator", validator=True, stake=1000)

    def tearDown(self):
        self.tmp.cleanup()

    def validator(self) -> Validator:
        # A fresh instance each run, as a scheduled job would start: state comes from disk.
        return Validator(self.chain, "validator", "validator", NETUID, self.state, self.cache, self.labels,
                         allow_file_urls=True)

    def visible(self, moment: float) -> dict:
        return {w: self.history[w] for w in self.labels.published_before(moment)}

    def play_week(self, week: str) -> None:
        deadline = weeks.cutoff(week).timestamp()
        submit_at = deadline - 1800
        self.chain.advance_to(submit_at)
        seen = self.visible(submit_at)
        reference = miner.forecast(seen, week)

        miner.submit(self.chain, "honest", "honest", NETUID, week, reference, self.files, now=submit_at)
        miner.submit(self.chain, "insider", "insider", NETUID, week, self.history[week], self.files, now=submit_at)

        # Withholder: commits, then clears its key before the deadline.
        miner.submit(self.chain, "withholder", "withholder", NETUID, week, reference, self.files, now=submit_at)
        self.chain.commit("withholder", NETUID, seal.key_channel(week), "")

        # Wrong round: a key that would only open long after the deadline.
        plaintext = miner.forecast_file.make(NETUID, week, "wrong-round", reference)
        blob, key = seal.seal(plaintext, seal.aad(NETUID, week, "wrong-round"))
        url = self.files.put(blob, seal.cid(blob))
        self.chain.commit("wrong-round", NETUID, seal.file_channel(week), seal.file_commitment(week, seal.cid(blob), url))
        self.chain.commit("wrong-round", NETUID, seal.key_channel(week), seal.key_commitment(week, seal.cid(blob), key),
                          reveal_round=weeks.reveal_round(week) + 1000)

        # Copycat: re-posts the honest miner's public file commitment. It never has the key.
        honest_file = self.chain.read_channel(NETUID, "honest", seal.file_channel(week)).data
        self.chain.commit("copycat", NETUID, seal.file_channel(week), honest_file)

        self.validator().tick(now=deadline - 600)  # mid-window run: collects and keeps copies

        # Late: its transactions land ten minutes after the cutoff.
        self.chain.advance_to(deadline + 600)
        miner.submit(self.chain, "late", "late", NETUID, week, self.history[week], self.files, now=deadline - 1)

        self.chain.advance_to(deadline + 900)
        self.validator().tick(now=deadline + 900)  # after the reveal: opens, scores what SEC has published

    def test_six_weeks(self):
        played = [weeks.shift(FIRST_WEEK, i) for i in range(ROUNDS)]
        for week in played:
            self.play_week(week)
        last = weeks.cutoff(played[-1]).timestamp() + 25 * 3600  # past the retry window for the last week
        self.chain.advance_to(last)
        self.validator().tick(now=last)

        v = self.validator()
        entries = v.state["entries"]
        for week in played:
            e = entries[week]
            self.assertEqual(e["honest"]["status"], "ok", week)
            self.assertEqual(e["insider"]["status"], "ok", week)
            self.assertEqual(e["withholder"]["status"], "no key", week)
            self.assertEqual(e["late"]["status"], "late", week)
            self.assertEqual(e["wrong-round"]["status"], "wrong reveal round", week)
            self.assertEqual(e["copycat"]["status"], "no key", week)
            self.assertNotIn("validator", e)

        # Labels arrive two weeks after each cutoff, so the first four weeks are scored.
        scored = sorted(v.state["scored"])
        self.assertEqual(scored, played[:4])
        scores = v.state["scores"]
        for week in scored:
            for cheat in ("withholder", "wrong-round", "copycat"):
                self.assertEqual(scores[cheat][week], -1.0, (cheat, week))
            self.assertNotIn("late", scores)  # never on time, so it never joined: no score and no weight
            self.assertGreater(scores["insider"][week], 0.5)
            self.assertGreater(scores["insider"][week], scores["honest"][week])

        weights = self.chain.weights["validator"]
        self.assertAlmostEqual(sum(weights.values()), 1.0, places=6)
        for cheat in ("withholder", "late", "wrong-round", "copycat"):
            self.assertNotIn(self.uids[cheat], weights)
        self.assertGreater(weights[self.uids["insider"]], 0.5)

    def test_tick_is_repeatable(self):
        self.play_week(FIRST_WEEK)
        before = self.state.read_text(encoding="utf-8")
        self.validator().tick(now=weeks.cutoff(FIRST_WEEK).timestamp() + 900)
        self.assertEqual(self.state.read_text(encoding="utf-8"), before)

    def test_late_recommit_cannot_replace_an_on_time_file(self):
        week = FIRST_WEEK
        deadline = weeks.cutoff(week).timestamp()
        self.chain.advance_to(deadline - 1800)
        seen = self.visible(deadline - 1800)
        first = miner.submit(self.chain, "honest", "honest", NETUID, week, miner.forecast(seen, week), self.files, now=deadline - 1800)
        self.validator().tick(now=deadline - 600)
        self.chain.advance_to(deadline + 60)
        miner.submit(self.chain, "honest", "honest", NETUID, week, self.history[week], self.files, now=deadline - 1)
        self.chain.advance_to(deadline + 900)
        v = self.validator()
        v.tick(now=deadline + 900)
        entry = v.state["entries"][week]["honest"]
        self.assertEqual(entry["cid"], first["cid"])
        self.assertEqual(entry["status"], "ok")  # the original key revealed at the deadline; the late one is ignored

    def test_file_links_from_the_chain_are_not_followed(self):
        blob = b"NCF1" + b"\0" * 40
        url = self.files.put(blob, seal.cid(blob))
        with self.assertRaises(seal.SealError):
            store.fetch(seal.cid(blob), url)  # file:// refused without allow_file
        self.assertEqual(store.fetch(seal.cid(blob), url, allow_file=True), blob)


if __name__ == "__main__":
    unittest.main()
