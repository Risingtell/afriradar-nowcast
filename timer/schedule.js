// The timetable, in UTC. Same slots as the `schedule` block in .github/workflows/subnet.yml.
// At most one job per minute: the workflow keeps a single run waiting, so stacked starts would be dropped.
const SLOTS = [
  { job: "validate", minute: 17 }, // every hour: weights must land inside the 5000-block activity cutoff
  { job: "mine", minute: 5, hours: [9, 13, 17], days: [4, 5] }, // Thu, Fri: before Friday's 22:59 cutoff
  { job: "publish", minute: 40, hours: [6, 10, 14], days: [1, 2, 3, 4, 5] }, // weekdays: new SEC report?
  { job: "adversaries", minute: 35, hours: [18, 21], days: [4, 5] }, // Thu, Fri: copycat + lazy, after the miner
];

const MINUTE = 60_000;

export function jobAt(ms) {
  const t = new Date(ms);
  const slot = SLOTS.find(
    (s) =>
      s.minute === t.getUTCMinutes() &&
      (!s.hours || s.hours.includes(t.getUTCHours())) &&
      (!s.days || s.days.includes(t.getUTCDay())),
  );
  return slot ? slot.job : null;
}

/** The first slot strictly after `ms`, as { at, job }. */
export function nextSlot(ms) {
  for (let at = (Math.floor(ms / MINUTE) + 1) * MINUTE; ; at += MINUTE) {
    const job = jobAt(at);
    if (job) return { at, job };
  }
}
