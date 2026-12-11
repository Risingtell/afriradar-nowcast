import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

registerHooks({
  resolve: (name, ctx, next) =>
    name === "cloudflare:workers"
      ? { url: "data:text/javascript,export class DurableObject{constructor(c,e){this.ctx=c;this.env=e}}", shortCircuit: true }
      : next(name, ctx),
});
const { start, Timer } = await import("../worker.js");

const env = { REPO: "o/r", WORKFLOW: "subnet.yml", REF: "main", GITHUB_TOKEN: "k\n" };

function github(...answers) {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url, ...init });
    const answer = answers.shift();
    if (answer instanceof Error) throw answer;
    return new Response(null, { status: answer });
  };
  return calls;
}

function timer(saved = {}) {
  const data = new Map(Object.entries(saved));
  const store = {
    alarm: null,
    get: async (k) => data.get(k),
    put: async (k, v) => void data.set(k, v),
    getAlarm: async () => store.alarm,
    setAlarm: async (at) => void (store.alarm = at),
  };
  return { object: new Timer({ storage: store }, env), store, data };
}

test("asks GitHub for the job by name, with the stray newline off the key", async () => {
  const calls = github(204);
  assert.equal(await start(env, "mine", 0), "started");
  assert.equal(calls[0].url, "https://api.github.com/repos/o/r/actions/workflows/subnet.yml/dispatches");
  assert.equal(calls[0].headers.Authorization, "Bearer k");
  assert.deepEqual(JSON.parse(calls[0].body), { ref: "main", inputs: { job: "mine" } });
});

test("retries an outage, not a refused key", async () => {
  assert.equal(github(502, new TypeError("x"), 204).length, 0);
  assert.equal(await start(env, "validate", 0), "started");
  const calls = github(401);
  assert.equal(await start(env, "validate", 0), "GitHub answered 401");
  assert.equal(calls.length, 1);
  assert.equal(await start({ ...env, GITHUB_TOKEN: undefined }, "validate", 0), "no GitHub key set");
});

test("an alarm starts its job, records it and arms the next slot, even when GitHub refuses", async () => {
  const due = { at: Date.now() - 50, job: "validate" };
  for (const [answer, result] of [[204, "started"], [403, "GitHub answered 403"]]) {
    const calls = github(answer);
    const { object, store, data } = timer({ next: due });
    await object.alarm();
    assert.equal(calls.length, 1);
    assert.ok(store.alarm > Date.now());
    assert.equal(data.get("starts")[0].result, result);
  }
});

test("an alarm that runs again after finishing does not start the following job early", async () => {
  const calls = github();
  const { object, store } = timer({ next: { at: Date.now() + 30 * 60_000, job: "mine" } });
  await object.alarm();
  assert.equal(calls.length, 0);
  assert.ok(store.alarm > Date.now());
});

test("the status page arms a stopped clock and never starts a job or shows the key", async () => {
  const calls = github();
  const { object, store } = timer();
  const status = await object.status();
  assert.ok(store.alarm > Date.now());
  assert.equal(status.key_set, true);
  assert.deepEqual(Object.keys(status), ["key_set", "next", "recent"]);
  assert.equal(calls.length, 0);
});
