"""Whether one of GitHub's own scheduled runs should stand down.

timer/ starts every job on time from outside GitHub; the workflow's own cron schedules are only a backup,
because GitHub drops some scheduled runs and runs others hours late. A late backup can land after the job
it backs up and out of order: on 25 December 2026 the adversaries' 21:35 UTC backup ran at 23:10, after
the week's cutoff, and the reference miner's 17:05 backup ran at 21:55, after the copycat had copied it.
So a backup run stands down when the timer already started the same job for the same slot, and runs
otherwise, including when the timer's run failed, so the backup still serves as a retry. Whatever the
timer did, a backup of the two jobs whose order matters stands down once it is too late to help: the
reference miner after 18:35 UTC, when the adversaries start, and the adversaries after 22:59 UTC, Friday's
cutoff. Any other doubt means run: a backup must never be able to switch itself off.

    gh run list --workflow subnet.yml --event workflow_dispatch --json createdAt,displayTitle,conclusion \\
        | python -m nowcast.backup --cron "35 18,21 * * 4,5" --job adversaries     # prints run or skip
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone

# The workflow's cron lines (.github/workflows/subnet.yml): minute, hours (None = every hour) and cron
# weekdays (Sunday = 0; None = every day). Change them together.
SCHEDULES = {
    "17 * * * *": (17, None, None),
    "5 9,13,17 * * 4,5": (5, (9, 13, 17), (4, 5)),
    "40 6,10,14 * * 1-5": (40, (6, 10, 14), (1, 2, 3, 4, 5)),
    "35 18,21 * * 4,5": (35, (18, 21), (4, 5)),
}
EARLY = timedelta(minutes=2)   # the timer's run can be created a moment before GitHub's clock says the slot
LATE = timedelta(minutes=30)   # well inside the gap between two slots of the same job
FAILED = {"failure", "cancelled", "timed_out", "startup_failure"}
# The latest UTC time of day, on the slot's own day, that a late backup still helps. Validate and publish
# do no harm late, so they have none.
USEFUL_UNTIL = {
    "5 9,13,17 * * 4,5": (18, 35),   # the reference miner must seal before the copycat copies it
    "35 18,21 * * 4,5": (22, 59),    # the adversaries must post before Friday's cutoff
}


def last_slot(cron: str, now: datetime) -> datetime:
    """The most recent time at or before `now` (UTC) that the cron line names."""
    minute, hours, days = SCHEDULES[cron]
    slot = now.replace(minute=minute, second=0, microsecond=0)
    if slot > now:
        slot -= timedelta(hours=1)
    for _ in range(24 * 8):
        if (hours is None or slot.hour in hours) and (days is None or slot.isoweekday() % 7 in days):
            return slot
        slot -= timedelta(hours=1)
    raise ValueError(f"no slot for {cron!r} in the last eight days")


def timer_ran(job: str, slot: datetime, runs: list[dict]) -> bool:
    """True when the timer started `job` for `slot` and that run has not failed (one still running counts).
    The workflow names a dispatched run "subnet <job>"."""
    for run in runs:
        if run.get("displayTitle") != f"subnet {job}" or run.get("conclusion") in FAILED:
            continue
        at = datetime.fromisoformat(str(run.get("createdAt", "")).replace("Z", "+00:00"))
        if slot - EARLY <= at <= slot + LATE:
            return True
    return False


def verdict(cron: str, job: str, runs_json: str, now: datetime) -> str:
    try:
        runs = json.loads(runs_json)
        if not isinstance(runs, list):
            return "run"
        slot = last_slot(cron, now)
        if cron in USEFUL_UNTIL:
            hour, minute = USEFUL_UNTIL[cron]
            if now > slot.replace(hour=hour, minute=minute):
                return "skip"
        return "skip" if timer_ran(job, slot, runs) else "run"
    except Exception as exc:  # noqa: BLE001 - any doubt runs the job
        print(f"backup check failed ({type(exc).__name__}: {exc}); running the job", file=sys.stderr)
        return "run"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m nowcast.backup")
    parser.add_argument("--cron", required=True)
    parser.add_argument("--job", required=True)
    args = parser.parse_args(argv)
    print(verdict(args.cron, args.job, sys.stdin.read(), datetime.now(timezone.utc)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
