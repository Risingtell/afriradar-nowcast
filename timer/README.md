# Timer

Starts the subnet's GitHub jobs on time. GitHub's own schedule skipped runs for hours at a stretch, and a validator
that stays silent for about 16 hours stops counting. The `schedule` block in `subnet.yml` stays as a backup.

It is a small Cloudflare Worker on the free plan. One Durable Object sets an alarm for the next slot, asks GitHub to
run that job, and sets the next alarm. The timetable is in `schedule.js`, and a test checks it against `subnet.yml`
for every minute of a week.

The public page shows the next slot and the last 30 starts. It cannot start a job.

## Set up

1. Create a fine-grained GitHub key for this repository only, with **Actions: Read and write**.
2. `npx wrangler deploy`
3. `npx wrangler secret put GITHUB_TOKEN`
4. Open the worker's address once. That sets the first alarm.

Tests: `npm test` (Node 22.15 or later).
