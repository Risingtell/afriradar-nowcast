"""Chain records as the live testnet returned them on 10 Dec 2026 (subnet 696), and a record that
cannot be read at all: neither may stop a validator."""
import unittest

from nowcast import seal, weeks
from nowcast.chain import FakeChain, channel_from_storage, sealed_from_storage
from test_hardening import WEEK, Base

CID = "bafkreifui4lhhkmwd6fcploredh4idqg6ueofvklnaojiwur6qftvyx2um"
FILE = f"nc1 2026-12-11 {CID} https://raw.githubusercontent.com/Risingtell/afriradar-nowcast/ops/forecasts/{CID}"
MANIFEST_HEX = ("0x6e636d313a323032362d31312d32373a32613233376630663462646532326236383232626161343536323731623338383a"
                "653935383065636635396466616461323a3366336238303636333836656633383835313963653435633563316261613362")


def record(*fields, block=8630165):
    return {"deposit": 0, "block": block, "info": {"fields": list(fields)}}


class ChannelFromStorage(unittest.TestCase):
    def test_long_record_arrives_as_text(self):
        self.assertGreater(len(FILE), 128)  # stored as BigRaw, which the SDK's own read cannot decode
        ch = channel_from_storage(record({"BigRaw": FILE}), None)
        self.assertEqual((ch.block, ch.data, ch.reveal_round, ch.revealed), (8630165, FILE, None, []))
        self.assertEqual(seal.parse_file_commitment(ch.data)["cid"], CID)

    def test_short_record_arrives_as_hex(self):
        ch = channel_from_storage(record({"Raw98": MANIFEST_HEX}), None)
        self.assertEqual(ch.data, bytes.fromhex(MANIFEST_HEX[2:]).decode())
        self.assertTrue(ch.data.startswith("ncm1:2026-11-27:"))

    def test_sealed_record_has_a_round_and_no_text(self):
        ch = channel_from_storage(record({"TimelockEncrypted": {"encrypted": "0xad05", "reveal_round": 34742193}}), None)
        self.assertEqual((ch.data, ch.reveal_round), (None, 34742193))

    def test_revealed_key_survives_the_active_record(self):
        text = seal.key_commitment("2026-12-11", CID, b"k" * 32)
        for shown in (text, "0x" + (b"\xb5\x01" + text.encode()).hex(), text.encode(), list(text.encode())):
            ch = channel_from_storage(None, [(shown, 8640000)])
            self.assertIsNone(ch.block)
            self.assertEqual(ch.revealed[0][0], 8640000)
            self.assertIn(text, ch.revealed[0][1])

    def test_no_content_raises(self):
        for value in ("0xzz", "0x", "0xff" * 90, "\x00", "", None, 7, {}, [300], [b"a"]):
            channel_from_storage(record({"BigRaw": value}), [(value, 1)])
        self.assertEqual(channel_from_storage(None, None).revealed, [])


class SealedFromStorage(unittest.TestCase):
    def test_reads_the_ciphertext_as_stored(self):
        for shown in ("0xad05ff", [0xAD, 0x05, 0xFF], b"\xad\x05\xff"):
            got = sealed_from_storage(record({"TimelockEncrypted": {"encrypted": shown, "reveal_round": 34742193}}))
            self.assertEqual(got, (8630165, {"encrypted": b"\xad\x05\xff", "reveal_round": 34742193}))
        as_pair = {"block": 9, "info": {"fields": [("TimelockEncrypted", {"encrypted": "0x01", "reveal_round": 5})]}}
        self.assertEqual(sealed_from_storage(as_pair), (9, {"encrypted": b"\x01", "reveal_round": 5}))

    def test_plain_or_missing_records_are_not_sealed(self):
        self.assertIsNone(sealed_from_storage(record({"BigRaw": FILE})))
        self.assertIsNone(sealed_from_storage(None))
        self.assertIsNone(sealed_from_storage(record({"TimelockEncrypted": {"encrypted": "0x00", "reveal_round": 1}}, block=0)))


class UnreadableMiner(Base):
    class Broken(FakeChain):
        broken = ()

        def read_channel(self, netuid, hotkey, channel):
            if hotkey in self.broken:
                raise ValueError("non-hexadecimal number found")
            return super().read_channel(netuid, hotkey, channel)

    def test_one_unreadable_miner_does_not_stop_the_week(self):
        chain = self.chain(self.Broken)
        chain.broken = ("attacker",)
        order = chain.metagraph
        chain.metagraph = lambda netuid: sorted(order(netuid), key=lambda n: n.hotkey)  # the attacker is read first
        cutoff = weeks.cutoff(WEEK).timestamp()
        self.honest(chain, WEEK, cutoff - 3600)
        report = self.validator(chain).tick(cutoff - 1800)
        self.assertIn(WEEK, report["collected"])
        self.assertTrue(any("attacker" in e for e in report["errors"]))
        after = weeks.round_time(weeks.reveal_round(WEEK)) + 600
        chain.advance_to(after)
        v = self.validator(chain)
        v.tick(after)
        self.assertEqual(v.state["entries"][WEEK]["honest"]["status"], "ok")

    def test_unreadable_key_is_not_withholding(self):
        chain = self.chain(self.Broken)
        cutoff = weeks.cutoff(WEEK).timestamp()
        self.honest(chain, WEEK, cutoff - 3600)
        self.validator(chain).tick(cutoff - 1800)
        late = cutoff + 30 * 3600
        chain.advance_to(late)
        chain.broken = ("honest",)
        v = self.validator(chain)
        v.tick(late)
        self.assertEqual(v.state["entries"][WEEK]["honest"]["status"], "pending")
        chain.broken = ()
        v = self.validator(chain)
        v.tick(late + 3600)
        self.assertEqual(v.state["entries"][WEEK]["honest"]["status"], "ok")


class LateJoiner(Base):
    def test_first_post_after_the_cutoff_costs_nothing(self):
        """Found by an outside reviewer on 11 Dec 2026: a miner whose first post missed the cutoff was
        scored -1 for that week and so lost its probation."""
        chain = self.chain()
        cutoff = weeks.cutoff(WEEK).timestamp()
        chain.advance_to(cutoff + 1800)
        self.honest(chain, WEEK, cutoff - 60)  # built for WEEK but lands on chain half an hour late
        v = self.validator(chain)
        v.tick(cutoff + 2400)
        self.assertEqual(v.state["entries"][WEEK]["honest"]["status"], "late")
        self.assertNotIn("honest", v.state["first"])
        following = weeks.shift(WEEK, 1)
        close = weeks.cutoff(following).timestamp()
        chain.advance_to(close - 7200)
        self.honest(chain, following, close - 7200)
        v.tick(close - 3600)
        self.assertEqual(v.state["first"]["honest"], following)
        end = close + 40 * 86400
        chain.advance_to(close + 3600)
        v.tick(close + 3600)
        self.assertIn("honest", v.weights({"honest"}))  # on probation, not locked out
        v.score(WEEK, end)
        self.assertNotIn(WEEK, v.state["scores"].get("honest", {}))


if __name__ == "__main__":
    unittest.main()


class WeightsTooSoon(Base):
    class Refusing(FakeChain):
        answer = ""

        def set_weights(self, hotkey, netuid, uids, values):
            raise RuntimeError(self.answer)

    def run_with(self, answer):
        chain = self.chain(self.Refusing)
        chain.answer = answer
        v = self.validator(chain)
        v.state["complete"] = {"honest": [WEEK]}  # someone to weight, so the chain is asked
        return v.tick(chain.genesis + 3600)

    def test_weights_set_minutes_ago_by_another_run_is_not_an_error(self):
        report = self.run_with(
            "Weights on netuid 696 were last set 82 blocks ago; the rate limit is 100 blocks. Retry in ~18 blocks"
        )
        self.assertEqual(report["errors"], [])
        self.assertIn("82 blocks", report["weights_skipped"])
        self.assertEqual(self.run_with("Module error: SubtensorModule.SettingWeightsTooFast")["errors"], [])

    def test_any_other_refusal_is_still_an_error(self):
        for answer in ["429 Too Many Requests: rate limit exceeded", "set_weights failed: NotEnoughStake"]:
            report = self.run_with(answer)
            self.assertNotIn("weights_skipped", report)
            self.assertEqual(len(report["errors"]), 1, answer)

