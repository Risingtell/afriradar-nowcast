import { DurableObject } from "cloudflare:workers";
import { nextSlot } from "./schedule.js";

const KEEP = 30; // starts remembered for the status page

/** One object that wakes itself for each slot, so it needs no cron trigger. */
export class Timer extends DurableObject {
  /** Arm the alarm if nothing is armed, then report. Safe for anyone to call: it never starts a job. */
  async status() {
    const store = this.ctx.storage;
    let next = await store.get("next");
    const armed = await store.getAlarm();
    // An alarm that is running reads as null; its slot is only moments old, so leave it alone.
    if (armed === null && (!next || Date.now() - next.at > 5 * 60_000)) next = await this.arm();
    const starts = (await store.get("starts")) ?? [];
    return { key_set: Boolean(this.env.GITHUB_TOKEN), next: show(next), recent: starts.map(show) };
  }

  async arm(after = 0) {
    const next = nextSlot(Math.max(Date.now(), after));
    await this.ctx.storage.put("next", next);
    await this.ctx.storage.setAlarm(next.at);
    return next;
  }

  async alarm() {
    const due = await this.ctx.storage.get("next");
    if (!due || due.at > Date.now() + 60_000) return void (await this.arm()); // a retry: that slot is done
    await this.arm(due.at); // first, so a failed start can never stop the clock
    const result = await start(this.env, due.job);
    if (result !== "started") console.error(`${due.job}: ${result}`);
    const starts = (await this.ctx.storage.get("starts")) ?? [];
    await this.ctx.storage.put("starts", [{ ...due, result }, ...starts].slice(0, KEEP));
  }
}

const show = ({ at, ...rest }) => ({ at: new Date(at).toISOString(), ...rest });

/** Ask GitHub to run one job. Never throws; a repeated start is harmless because every job is safe to rerun. */
export async function start(env, job, pause = 5000) {
  const key = (env.GITHUB_TOKEN ?? "").trim();
  if (!key) return "no GitHub key set";
  let result = "";
  for (let attempt = 0; attempt < 3; attempt++) {
    if (attempt) await new Promise((r) => setTimeout(r, pause));
    try {
      const res = await fetch(
        `https://api.github.com/repos/${env.REPO}/actions/workflows/${env.WORKFLOW}/dispatches`,
        {
          method: "POST",
          headers: {
            Authorization: `Bearer ${key}`,
            Accept: "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "nowcast-timer",
          },
          body: JSON.stringify({ ref: env.REF, inputs: { job } }),
          signal: AbortSignal.timeout(20_000),
        },
      );
      if (res.ok) return "started";
      result = `GitHub answered ${res.status}`;
      if (res.status < 500 && res.status !== 429) return result; // a bad key will not fix itself
    } catch (err) {
      result = `GitHub unreachable (${err.name})`;
    }
  }
  return result;
}

export default {
  async fetch(request, env) {
    if (new URL(request.url).pathname !== "/") return new Response("Not found", { status: 404 });
    const timer = env.TIMER.get(env.TIMER.idFromName("subnet"));
    return Response.json(await timer.status(), { headers: { "Cache-Control": "no-store" } });
  },
};
