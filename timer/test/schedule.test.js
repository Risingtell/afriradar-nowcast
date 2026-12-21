import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { jobAt, nextSlot } from "../schedule.js";

const at = (iso) => Date.parse(iso);

function field(spec, value) {
  return spec === "*" || spec.split(",").some((part) => {
    const [from, to = from] = part.split("-").map(Number);
    return value >= from && value <= to;
  });
}

test("every minute of a week matches the workflow's own cron lines", () => {
  const yml = readFileSync(new URL("../../.github/workflows/subnet.yml", import.meta.url), "utf8");
  const crons = [...yml.matchAll(/- cron: "([^"]+)"/g)].map((m) => m[1]);
  const jobs = ["validate", "mine", "publish", "adversaries"]; // the order they are listed in
  assert.equal(crons.length, 4);
  const monday = at("2026-12-14T00:00:00Z");
  for (let i = 0; i < 7 * 24 * 60; i++) {
    const ms = monday + i * 60_000;
    const t = new Date(ms);
    const due = jobs.filter((_, j) => {
      const [min, hour, , , day] = crons[j].split(" ");
      return field(min, t.getUTCMinutes()) && field(hour, t.getUTCHours()) && field(day, t.getUTCDay());
    });
    assert.ok(due.length <= 1);
    assert.equal(jobAt(ms), due[0] ?? null, t.toISOString());
  }
});

test("the next slot is strictly later, so a slot never fires twice", () => {
  assert.deepEqual(nextSlot(at("2026-12-11T09:17:00Z")), { at: at("2026-12-11T10:17:00Z"), job: "validate" });
  assert.deepEqual(nextSlot(at("2026-12-11T09:04:59.999Z")), { at: at("2026-12-11T09:05:00Z"), job: "mine" });
  assert.deepEqual(nextSlot(at("2026-12-13T23:20:00Z")), { at: at("2026-12-14T00:17:00Z"), job: "validate" });
  assert.deepEqual(nextSlot(at("2026-12-24T18:20:00Z")), { at: at("2026-12-24T18:35:00Z"), job: "adversaries" });
  assert.deepEqual(nextSlot(at("2026-12-25T21:20:00Z")), { at: at("2026-12-25T21:35:00Z"), job: "adversaries" });
});
