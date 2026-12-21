import datetime as dt
import math
import unittest
from pathlib import Path

from nowcast import forecast, labels, models, replay, scoring, seal, weeks
from nowcast.sec import ParseError

FIXTURES = Path(__file__).parent / "fixtures"
UTC = dt.timezone.utc


class WeeksTest(unittest.TestCase):
    def test_every_day_belongs_to_its_friday(self):
        self.assertEqual(weeks.friday("2026-12-14"), "2026-12-18")  # Monday
        self.assertEqual(weeks.friday("2026-12-18"), "2026-12-18")  # Friday
        self.assertEqual(weeks.friday("2026-12-20"), "2026-12-18")  # Sunday

    def test_cutoff_is_friday_2359_wat(self):
        self.assertEqual(weeks.cutoff("2026-12-18"), dt.datetime(2026, 12, 18, 22, 59, tzinfo=UTC))

    def test_current_week_rolls_over_at_the_cutoff(self):
        self.assertEqual(weeks.current_week(dt.datetime(2026, 12, 18, 22, 58, tzinfo=UTC)), "2026-12-18")
        self.assertEqual(weeks.current_week(dt.datetime(2026, 12, 18, 22, 59, tzinfo=UTC)), "2026-12-25")

    def test_reveal_round_is_the_first_round_after_the_deadline(self):
        deadline = weeks.cutoff("2026-12-18").timestamp()
        r = weeks.reveal_round("2026-12-18")
        self.assertGreater(weeks.round_time(r), deadline)
        self.assertLessEqual(weeks.round_time(r - 1), deadline)
        self.assertTrue(weeks.reveal_round_ok("2026-12-18", r))
        self.assertTrue(weeks.reveal_round_ok("2026-12-18", r + weeks.REVEAL_TOLERANCE_ROUNDS))
        self.assertFalse(weeks.reveal_round_ok("2026-12-18", r + weeks.REVEAL_TOLERANCE_ROUNDS + 1))
        self.assertFalse(weeks.reveal_round_ok("2026-12-18", r - 1))

    def test_drand_rounds_match_the_published_chain(self):
        # api.drand.sh quicknet served round 34590320 at unix 1796574328 (6 Dec 2026).
        self.assertEqual(weeks.round_at(1796574328), 34590321)

    def test_baseline_is_the_newest_published_week_before(self):
        self.assertEqual(weeks.baseline_week("2026-12-18", {"2026-11-27", "2026-12-04"}), "2026-12-04")
        self.assertIsNone(weeks.baseline_week("2026-12-18", {"2026-12-18"}))


class SealTest(unittest.TestCase):
    def test_cid_matches_ipfs(self):
        # The well-known CIDv1 (raw, sha2-256) of empty content.
        self.assertEqual(seal.cid(b""), "bafkreihdwdcefgh4dqkjv67uzcmw7ojee6xedzdetojuzjevtenxquvyku")

    def test_round_trip_and_binding(self):
        a = seal.aad(42, "2026-12-18", "5Hot")
        blob, key = seal.seal(b"forecast", a)
        self.assertEqual(seal.open_sealed(blob, key, a), b"forecast")
        with self.assertRaises(seal.SealError):
            seal.open_sealed(blob, key, seal.aad(42, "2026-12-18", "5Other"))  # replayed under another hotkey
        with self.assertRaises(seal.SealError):
            seal.open_sealed(blob, bytes(32), a)
        with self.assertRaises(seal.SealError):
            seal.open_sealed(blob[:-1], key, a)
        with self.assertRaises(seal.SealError):
            seal.check_cid(blob + b"x", seal.cid(blob))

    def test_commitments_round_trip(self):
        file_cid = seal.cid(b"x")
        text = seal.file_commitment("2026-12-18", file_cid, "https://example.org/f")
        self.assertEqual(seal.parse_file_commitment(text), {"week": "2026-12-18", "cid": file_cid, "url": "https://example.org/f"})
        self.assertEqual(seal.parse_file_commitment(seal.file_commitment("2026-12-18", file_cid))["url"], "")
        key = bytes(range(32))
        self.assertEqual(seal.parse_key_commitment(seal.key_commitment("2026-12-18", file_cid, key))["key"], key)
        for bad in ("", "nc1 2026-12-18", "nc2 2026-12-18 %s" % file_cid, "nc1 2026-12-18 notacid"):
            with self.assertRaises(seal.SealError):
                seal.parse_file_commitment(bad)
        with self.assertRaises(seal.SealError):
            seal.parse_key_commitment("nck1 2026-12-18 %s AAAA" % file_cid)  # key too short

    def test_channels_rotate_over_four_weeks(self):
        chans = [seal.file_channel(weeks.shift("2026-12-18", i)) for i in range(5)]
        self.assertEqual(len(set(chans[:4])), 4)
        self.assertEqual(chans[0], chans[4])
        self.assertTrue(all(seal.key_channel(weeks.shift("2026-12-18", i)) == c + 1 for i, c in enumerate(chans)))
        self.assertTrue(set(chans).isdisjoint({seal.manifest_channel(weeks.shift("2026-12-18", i)) for i in range(4)}))


class ForecastTest(unittest.TestCase):
    def test_round_trip(self):
        blob = forecast.make(42, "2026-12-18", "5Hot", {"money-market/a": {"size": 1e9, "yield": 0.18}})
        self.assertEqual(forecast.parse(blob, netuid=42, week="2026-12-18", hotkey="5Hot"), {"money-market/a": {"size": 1e9, "yield": 0.18}})

    def test_a_file_for_another_hotkey_or_week_is_rejected(self):
        blob = forecast.make(42, "2026-12-18", "5Hot", {})
        for kw in ({"netuid": 1, "week": "2026-12-18", "hotkey": "5Hot"}, {"netuid": 42, "week": "2026-12-25", "hotkey": "5Hot"}, {"netuid": 42, "week": "2026-12-18", "hotkey": "5X"}):
            with self.assertRaises(forecast.ForecastError):
                forecast.parse(blob, **kw)
        with self.assertRaises(forecast.ForecastError):
            forecast.parse(b"not json", netuid=42, week="2026-12-18", hotkey="5Hot")

    def test_insane_values_become_missing_targets(self):
        blob = b'{"format":1,"hotkey":"h","netuid":1,"targets":{"a":{"size":-5,"yield":17.5},"b":{"size":true,"yield":"x"}},"week":"2026-12-18"}'
        self.assertEqual(forecast.parse(blob, netuid=1, week="2026-12-18", hotkey="h"), {"a": {"size": None, "yield": None}, "b": {"size": None, "yield": None}})


class ScoringTest(unittest.TestCase):
    base = {"a": {"size": 100.0, "yield": 0.18}, "b": {"size": 200.0, "yield": 0.20}}
    truth = {"a": {"size": 110.0, "yield": 0.19}, "b": {"size": 190.0, "yield": 0.20}}

    def test_baseline_scores_zero_and_truth_scores_high(self):
        self.assertEqual(scoring.score_week(self.base, self.base, self.truth).score, 0.0)
        perfect = scoring.score_week(self.truth, self.base, self.truth)
        # b's yield did not move, so the baseline was exactly right there and the best skill is 0.
        self.assertAlmostEqual(perfect.size, 1.0)
        self.assertAlmostEqual(perfect.yield_, 0.5)
        self.assertAlmostEqual(perfect.score, 0.6 * 1.0 + 0.4 * 0.5)

    def test_resubmitting_the_baseline_through_a_file_scores_exactly_zero(self):
        # Published figures can carry more digits than a forecast file keeps. Both sides are compared at
        # the file's precision, so a miner that resubmits them still scores exactly 0, never a hair above.
        base = {"a": {"size": 1234567.894, "yield": 0.18123456}, "b": {"size": 200.0, "yield": 0.2000004}}
        truth = {"a": {"size": 1234567.89, "yield": 0.1812345}, "b": {"size": 200.004, "yield": 0.2}}
        sent = forecast.parse(forecast.make(1, "2026-12-25", "hk", base), netuid=1, week="2026-12-25", hotkey="hk")
        self.assertNotEqual(sent["a"], base["a"])  # the file dropped digits
        self.assertEqual(scoring.score_week(sent, base, truth).score, 0.0)

    def test_missing_targets_and_unopenable_files_score_minus_one(self):
        self.assertEqual(scoring.score_week(None, self.base, self.truth).score, -1.0)
        partial = scoring.score_week({"a": self.truth["a"]}, self.base, self.truth)
        self.assertEqual(partial.missing, 2)
        self.assertAlmostEqual(partial.score, 0.6 * (1 - 1) / 2 + 0.4 * (1 - 1) / 2 + 0.0)

    def test_skill_is_clipped_and_floored(self):
        self.assertEqual(scoring.skill(0.01, 5.0, scoring.SIZE_FLOOR), -1.0)
        # Baseline error below the floor: improvement is measured against the floor, not a tiny number.
        self.assertAlmostEqual(scoring.skill(0.001, 0.0, scoring.SIZE_FLOOR), 0.001 / scoring.SIZE_FLOOR)

    def test_targets_need_a_valid_baseline_truth_and_history(self):
        truth = dict(self.truth, a={"size": 110.0, "yield": None})
        sizes, yields = scoring.targets(self.base, truth)
        self.assertEqual((sizes, yields), (["a", "b"], ["b"]))
        sizes, yields = scoring.targets(self.base, truth, eligible={"b"})
        self.assertEqual((sizes, yields), (["b"], ["b"]))
        self.assertIsNone(scoring.score_week(self.base, {}, self.truth).score)

    def test_rolling_shrinks_a_new_miner(self):
        self.assertAlmostEqual(scoring.rolling([0.8]), 0.1)
        self.assertAlmostEqual(scoring.rolling([0.5] * 10), 0.5)

    def test_weights(self):
        w = scoring.weights({"m1": 0.3, "m2": 0.1, "m3": -0.2}, {"new"}, "owner")
        self.assertAlmostEqual(sum(w.values()), 1.0)
        self.assertAlmostEqual(w["new"], 0.05)
        self.assertAlmostEqual(w["m1"], 0.95 * 0.75)
        self.assertNotIn("m3", w)
        self.assertNotIn("owner", w)
        w = scoring.weights({"m3": -0.2}, set(), "owner")
        self.assertEqual(w, {"owner": 1.0})
        w = scoring.weights({}, {"a", "b"}, "owner")
        self.assertAlmostEqual(w["a"], 0.025)
        self.assertAlmostEqual(w["owner"], 0.95)

    def test_seasoned_needs_two_published_weeks(self):
        history = {"w1": {"a": {"size": 1}}, "w2": {"a": {"size": 1}, "b": {"size": 1}}}
        self.assertEqual(scoring.seasoned(history, "w2"), {"a"})
        self.assertEqual(scoring.seasoned(history, "w1"), set())


class LabelsTest(unittest.TestCase):
    def test_label_from_a_real_report(self):
        label = labels.from_file(FIXTURES / "sec-2026-10-23.xlsx", "https://sec.gov.ng/x.xlsx")
        self.assertEqual(label["week"], "2026-10-23")
        funds = label["funds"]
        self.assertGreaterEqual(len(funds), 45)
        self.assertTrue(all(k.startswith("money-market/") for k in funds))
        self.assertTrue(all(v["size"] is None or v["size"] > 0 for v in funds.values()))
        self.assertTrue(all(v["yield"] is None or 0 <= v["yield"] < 0.5 for v in funds.values()))
        again = labels.from_file(FIXTURES / "sec-2026-10-23.xlsx", "https://sec.gov.ng/x.xlsx")
        self.assertEqual(label["manifest"], again["manifest"])
        text = labels.manifest_text(label["manifest"])
        self.assertTrue(text.startswith("ncm1:2026-10-23:"))
        self.assertLess(len(text), 128)

    def test_a_wrong_file_is_rejected(self):
        with self.assertRaises(Exception):
            labels.from_file(FIXTURES / "nothing.xlsx")


class ModelsAndReplayTest(unittest.TestCase):
    def history(self):
        h = {}
        for i in range(20):
            week = weeks.shift("2026-01-02", i)
            h[week] = {
                "money-market/a": {"size": 100.0 * 1.01 ** i, "yield": 0.18 + 0.001 * (i % 3)},
                "money-market/b": {"size": 50.0 * 0.995 ** i, "yield": 0.15},
            }
        return h

    def test_reference_projects_steady_growth(self):
        h = self.history()
        base, target = weeks.shift("2026-01-02", 15), weeks.shift("2026-01-02", 17)
        f = models.reference(h, base, target)
        self.assertAlmostEqual(f["money-market/a"]["size"], h[target]["money-market/a"]["size"])
        self.assertEqual(f["money-market/b"]["yield"], 0.15)

    def test_replay_pays_skill_and_not_noise(self):
        result = replay.run(self.history(), seed=1)
        s = result["summary"]
        self.assertEqual(s["baseline"]["mean_week_score"], 0.0)
        self.assertGreater(s["insider"]["mean_weight"], s["baseline"]["mean_weight"])
        # Random spreads earn nothing once scored; before that they only share the capped probation pool.
        for row in result["rows"]:
            if row["miner"].startswith("sybil"):
                if row["probation"]:
                    self.assertLessEqual(row["weight"], scoring.PROBATION_SHARE)
                else:
                    self.assertEqual(row["weight"], 0.0)
        for week in result["weeks"]:
            total = sum(r["weight"] for r in result["rows"] if r["week"] == week)
            self.assertAlmostEqual(total, 1.0, places=2)


if __name__ == "__main__":
    unittest.main()
