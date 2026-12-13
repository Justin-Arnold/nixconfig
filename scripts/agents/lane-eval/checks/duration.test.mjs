// The duration task's checks: each case is a test of its own, so a lane
// that gets most of them right scores most of them.
import { test } from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { pathToFileURL } from "node:url";

const mod = await import(pathToFileURL(path.join(process.env.EVAL_DIR, "duration.js")).href);

const reads = {
  "1h30m": 5400,
  "1h 30m": 5400,
  "2d": 172800,
  "90s": 90,
  "45": 45,
  "0": 0,
  "0s": 0,
  "1w 2d 3h": 788400,
  "1w2d3h4m5s": 788645,
  "1H30M": 5400,
  "1.5h": 5400,
  "0.5m": 30,
  "1.25s": 1,
  "0.75s": 1,
  "  10m  ": 600,
  "1d1s": 86401,
  "1h 0m": 3600,
};
for (const [text, seconds] of Object.entries(reads)) {
  test(`reads ${JSON.stringify(text)}`, () => {
    assert.equal(mod.parseDuration(text), seconds);
  });
}

const refuses = ["", "   ", "-5", "-1h", "h", "1x", "30m1h", "1h1h", "1h30", "abc", "1h!", "1.5.2h", "m5"];
for (const text of refuses) {
  test(`refuses ${JSON.stringify(text)}`, () => {
    assert.throws(() => mod.parseDuration(text), RangeError);
  });
}

test("reads back what it formats", () => {
  for (const n of [0, 1, 59, 60, 61, 3599, 3600, 86399, 86400, 604800, 694861, 1234567]) {
    assert.equal(mod.parseDuration(mod.formatDuration(n)), n, `n = ${n}`);
  }
});

test("still formats as before", () => {
  assert.equal(mod.formatDuration(5400), "1h 30m");
  assert.equal(mod.formatDuration(0), "0s");
  assert.throws(() => mod.formatDuration(-1), RangeError);
});
