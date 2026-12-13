import { test } from "node:test";
import assert from "node:assert/strict";
import { formatDuration } from "./duration.js";

test("formats seconds", () => {
  assert.equal(formatDuration(0), "0s");
  assert.equal(formatDuration(5400), "1h 30m");
  assert.equal(formatDuration(694861), "1w 1d 1h 1m 1s");
});

test("refuses what isn't whole seconds", () => {
  assert.throws(() => formatDuration(-1), RangeError);
  assert.throws(() => formatDuration(1.5), RangeError);
});
