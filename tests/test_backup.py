"""GitHub's late backup runs stand down when the timer already ran the slot, and run otherwise."""
import json
import re
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nowcast import backup

ADVERSARIES, MINE, PUBLISH, VALIDATE = "35 18,21 * * 4,5", "5 9,13,17 * * 4,5", "40 6,10,14 * * 1-5", "17 * * * *"


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def run(job: str, at: str) -> dict:
    return {"displayTitle": f"subnet {job}", "createdAt": at}


class BackupTest(unittest.TestCase):
    def test_last_slot(self):
        # 25 December 2026 was a Friday: the late backups seen that night.
        self.assertEqual(backup.last_slot(ADVERSARIES, utc("2026-12-25T23:10:09")), utc("2026-12-25T21:35"))
        self.assertEqual(backup.last_slot(MINE, utc("2026-12-25T21:55:03")), utc("2026-12-25T17:05"))
        self.assertEqual(backup.last_slot(VALIDATE, utc("2026-12-25T19:52:39")), utc("2026-12-25T19:17"))
        self.assertEqual(backup.last_slot(VALIDATE, utc("2026-12-25T19:17:00")), utc("2026-12-25T19:17"))
        self.assertEqual(backup.last_slot(VALIDATE, utc("2026-12-25T19:16:59")), utc("2026-12-25T18:17"))
        self.assertEqual(backup.last_slot(PUBLISH, utc("2026-12-25T20:04:44")), utc("2026-12-25T14:40"))
        # Over a weekend the last mining slot is Friday's.
        self.assertEqual(backup.last_slot(MINE, utc("2026-12-28T10:00")), utc("2026-12-25T17:05"))
        self.assertEqual(backup.last_slot(ADVERSARIES, utc("2026-12-24T20:00")), utc("2026-12-24T18:35"))

    def test_late_backup_stands_down_when_the_timer_ran_the_slot(self):
        runs = [run("adversaries", "2026-12-25T21:35:00Z"), run("validate", "2026-12-25T21:17:00Z")]
        self.assertEqual(backup.verdict(ADVERSARIES, "adversaries", _json(runs), utc("2026-12-25T22:40")), "skip")

    def test_backup_runs_when_the_timer_missed_the_slot(self):
        # Only another job's run, and the same job's previous slot: neither is this slot's.
        runs = [run("validate", "2026-12-25T21:17:00Z"), run("adversaries", "2026-12-25T18:35:00Z"),
                run("adversaries", "2026-12-25T22:20:00Z")]
        self.assertEqual(backup.verdict(ADVERSARIES, "adversaries", _json(runs), utc("2026-12-25T22:40")), "run")

    def test_backup_retries_when_the_timer_run_failed(self):
        now = utc("2026-12-25T22:40")
        for conclusion in ("failure", "cancelled", "timed_out", "startup_failure"):
            runs = [dict(run("adversaries", "2026-12-25T21:35:00Z"), conclusion=conclusion)]
            self.assertEqual(backup.verdict(ADVERSARIES, "adversaries", _json(runs), now), "run", conclusion)
        for conclusion in ("success", "", None):  # finished well, or still running
            runs = [dict(run("adversaries", "2026-12-25T21:35:00Z"), conclusion=conclusion)]
            self.assertEqual(backup.verdict(ADVERSARIES, "adversaries", _json(runs), now), "skip", conclusion)

    def test_a_backup_too_late_to_help_stands_down_even_when_the_timer_missed(self):
        # The 25 December incidents, had the timer's runs failed: still too late to run.
        self.assertEqual(backup.verdict(MINE, "mine", "[]", utc("2026-12-25T21:55:03")), "skip")
        self.assertEqual(backup.verdict(ADVERSARIES, "adversaries", "[]", utc("2026-12-25T23:10:09")), "skip")
        # In time to help, the same backups run.
        self.assertEqual(backup.verdict(MINE, "mine", "[]", utc("2026-12-25T18:35")), "run")
        self.assertEqual(backup.verdict(MINE, "mine", "[]", utc("2026-12-25T18:36")), "skip")
        self.assertEqual(backup.verdict(ADVERSARIES, "adversaries", "[]", utc("2026-12-25T22:59")), "run")
        self.assertEqual(backup.verdict(ADVERSARIES, "adversaries", "[]", utc("2026-12-25T23:00")), "skip")
        self.assertEqual(backup.verdict(ADVERSARIES, "adversaries", "[]", utc("2026-12-25T22:50")), "run")
        # Jobs that do no harm late have no limit.
        self.assertEqual(backup.verdict(PUBLISH, "publish", "[]", utc("2026-12-25T23:50")), "run")
        self.assertEqual(backup.verdict(VALIDATE, "validate", "[]", utc("2026-12-25T23:50")), "run")

    def test_a_run_without_the_job_in_its_name_does_not_count(self):
        runs = [{"displayTitle": "subnet", "createdAt": "2026-12-25T17:05:00Z"}]
        self.assertEqual(backup.verdict(MINE, "mine", _json(runs), utc("2026-12-25T18:00")), "run")

    def test_any_doubt_runs_the_job(self):
        now = utc("2026-12-25T22:40")
        for bad in ("", "not json", "{}", '[{"displayTitle": "subnet adversaries", "createdAt": "garbage"}]'):
            self.assertEqual(backup.verdict(ADVERSARIES, "adversaries", bad, now), "run", bad)
        self.assertEqual(backup.verdict("0 0 * * *", "validate", "[]", now), "run")  # a cron line it does not know

    def test_schedules_match_the_workflow(self):
        text = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "subnet.yml").read_text(encoding="utf-8")
        crons = set(re.findall(r'- cron: "([^"]+)"', text))
        self.assertEqual(crons, set(backup.SCHEDULES))


def _json(runs: list[dict]) -> str:
    return json.dumps(runs)

