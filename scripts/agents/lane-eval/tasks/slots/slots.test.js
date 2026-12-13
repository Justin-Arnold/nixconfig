import { test } from "node:test";
import assert from "node:assert/strict";
import { freeSlots, toMinutes, toTime } from "./slots.js";

test("reads and writes times", () => {
  assert.equal(toMinutes("9:05"), 545);
  assert.equal(toMinutes("24:00"), 1440);
  assert.equal(toTime(545), "09:05");
  assert.throws(() => toMinutes("9.05"), RangeError);
});

test("a free day is one slot", () => {
  assert.deepEqual(freeSlots([], "09:00", "17:00", 30), [{ start: "09:00", end: "17:00" }]);
});

test("finds the gaps between meetings", () => {
  const busy = [
    { start: "09:00", end: "09:30" },
    { start: "11:00", end: "12:00" },
  ];
  assert.deepEqual(freeSlots(busy, "09:00", "13:00", 30), [
    { start: "09:30", end: "11:00" },
    { start: "12:00", end: "13:00" },
  ]);
});

test("skips gaps that are too short", () => {
  const busy = [
    { start: "09:00", end: "09:50" },
    { start: "10:00", end: "11:00" },
  ];
  assert.deepEqual(freeSlots(busy, "09:00", "11:30", 15), [{ start: "11:00", end: "11:30" }]);
});
