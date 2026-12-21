"""The copycat adversary on an in-memory chain: it copies only a matching file and key pair, waits while
its target is between its two commitments, and never posts after the cutoff."""
import unittest

from nowcast import adversary, seal, weeks
from nowcast.chain import FakeChain

WEEK = "2026-12-25"
NETUID = 3


def cid(char: str) -> str:
    return "bafkrei" + char * 52


class CopyForecastTest(unittest.TestCase):
    def setUp(self):
        self.deadline = weeks.cutoff(WEEK).timestamp()
        self.chain = FakeChain(NETUID, genesis=self.deadline - 86400)
        for hotkey in ("target", "copycat"):
            self.chain.register(hotkey)
        self.now = self.deadline - 3600
        self.chain.advance_to(self.now)
        self.fc, self.kc = seal.file_channel(WEEK), seal.key_channel(WEEK)

    def post_file(self, char: str) -> None:
        self.chain.commit("target", NETUID, self.fc, seal.file_commitment(WEEK, cid(char), "https://example.org/" + cid(char)))

    def post_key(self, char: str) -> None:
        self.chain.commit("target", NETUID, self.kc, seal.key_commitment(WEEK, cid(char), char.encode() * 32),
                          reveal_round=weeks.reveal_round(WEEK))

    def copy(self, **kw):
        kw.setdefault("sleep", lambda s: None)
        return adversary.copy_forecast(self.chain, "copycat", NETUID, WEEK, "target", now=self.now, **kw)

    def test_copies_the_pair_as_stored_and_the_chain_reveals_the_same_key(self):
        self.post_file("a")
        self.post_key("a")
        result = self.copy()
        self.assertTrue(result["copied"], result)
        self.assertEqual(result["cid"], cid("a"))
        self.assertEqual(self.chain.read_channel(NETUID, "copycat", self.fc).data,
                         self.chain.read_channel(NETUID, "target", self.fc).data)
        self.assertEqual(self.chain.sealed[("copycat", self.kc)][:2], self.chain.sealed[("target", self.kc)][:2])
        self.chain.advance_to(self.deadline + 600)
        revealed = [self.chain.read_channel(NETUID, h, self.kc).revealed[-1][1] for h in ("target", "copycat")]
        self.assertEqual(revealed[0], revealed[1])

    def test_waits_while_the_target_is_between_its_commitments(self):
        self.post_file("a")
        self.post_key("a")
        self.post_file("b")  # the target's next file is out; its key is still the one for file a
        pauses = []

        def sleep(seconds):
            pauses.append(seconds)
            self.post_key("b")  # the target finishes its run while the copycat waits

        result = self.copy(sleep=sleep)
        self.assertTrue(result["copied"], result)
        self.assertEqual(result["cid"], cid("b"))
        self.assertEqual(pauses, [adversary.PAUSE_SECONDS])

    def test_waits_for_a_key_that_is_not_out_yet(self):
        self.post_file("a")  # the target's file is out; its key lands while the copycat waits
        pauses = []

        def sleep(seconds):
            pauses.append(seconds)
            self.post_key("a")

        result = self.copy(sleep=sleep)
        self.assertTrue(result["copied"], result)
        self.assertEqual(result["cid"], cid("a"))
        self.assertEqual(pauses, [adversary.PAUSE_SECONDS])

    def test_starts_again_when_the_target_reposts_during_the_copy(self):
        self.post_file("a")
        self.post_key("a")
        read_sealed, calls = self.chain.read_sealed, []

        def busy(netuid, hotkey, channel):
            if not calls:  # a whole new forecast lands between the copycat's reads
                calls.append(1)
                self.post_file("b")
                self.post_key("b")
            return read_sealed(netuid, hotkey, channel)

        self.chain.read_sealed = busy
        result = self.copy()
        self.assertTrue(result["copied"], result)
        self.assertEqual(result["cid"], cid("b"))
        copied_file = seal.parse_file_commitment(self.chain.read_channel(NETUID, "copycat", self.fc).data)
        copied_key = seal.parse_key_commitment(self.chain.sealed[("copycat", self.kc)][0])
        self.assertEqual(copied_key["cid"], copied_file["cid"])

    def test_gives_up_on_a_pair_that_never_matches(self):
        self.post_key("a")
        self.post_file("b")
        result = self.copy(attempts=3)
        self.assertFalse(result["copied"])
        self.assertIn("between", result["reason"])
        self.assertIsNone(self.chain.read_channel(NETUID, "copycat", self.fc).data)

    def test_nothing_to_copy(self):
        self.assertIn("no file record", self.copy()["reason"])
        self.post_file("a")
        pauses = []
        result = self.copy(sleep=pauses.append)
        self.assertFalse(result["copied"])
        self.assertIn("no sealed key", result["reason"])
        self.assertEqual(len(pauses), adversary.ATTEMPTS - 1)  # it waited the whole time before giving up

    def test_never_after_the_cutoff(self):
        self.post_file("a")
        self.post_key("a")
        with self.assertRaises(ValueError):
            adversary.copy_forecast(self.chain, "copycat", NETUID, WEEK, "target", now=self.deadline)


if __name__ == "__main__":
    unittest.main()
