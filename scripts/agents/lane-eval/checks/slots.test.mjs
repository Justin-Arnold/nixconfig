// The slots task's checks: the two reports, each of the two causes on its
// own, and the cases that worked before.
import { test } from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { pathToFileURL } from "node:url";

const { freeSlots } = await import(pathToFileURL(path.join(process.env.EVAL_DIR, "slots.js")).href);
const b = (start, end) => ({ start, end });
const s = (start, end) => ({ start, end });

test("the first report", () => {
  assert.deepEqual(freeSlots([b("09:00", "10:00"), b("09:30", "09:45"), b("10:00", "11:00")], "09:00", "12:00", 15),
    [s("11:00", "12:00")]);
});

test("the second report", () => {
  assert.deepEqual(freeSlots([b("9:30", "10:15"), b("10:00", "10:30")], "9:00", "12:00", 30),
    [s("09:00", "09:30"), s("10:30", "12:00")]);
});

test("a meeting inside another doesn't shorten it", () => {
  assert.deepEqual(freeSlots([b("13:00", "15:00"), b("13:30", "14:00")], "12:00", "16:00", 30),
    [s("12:00", "13:00"), s("15:00", "16:00")]);
});

test("unpadded hours sort by time, not as text", () => {
  assert.deepEqual(freeSlots([b("10:00", "11:00"), b("9:00", "9:30")], "8:00", "12:00", 30),
    [s("08:00", "09:00"), s("09:30", "10:00"), s("11:00", "12:00")]);
});

test("unpadded and padded hours mix", () => {
  assert.deepEqual(freeSlots([b("13:00", "14:00"), b("9:00", "12:30"), b("09:15", "10:00")], "08:00", "15:00", 30),
    [s("08:00", "09:00"), s("12:30", "13:00"), s("14:00", "15:00")]);
});

test("meetings that only touch leave no gap", () => {
  assert.deepEqual(freeSlots([b("09:00", "10:00"), b("10:00", "11:00")], "09:00", "11:30", 15),
    [s("11:00", "11:30")]);
});

test("a gap exactly as long as asked counts", () => {
  assert.deepEqual(freeSlots([b("09:00", "10:00"), b("10:30", "12:00")], "09:00", "12:00", 30),
    [s("10:00", "10:30")]);
});

test("meetings outside the day don't matter", () => {
  assert.deepEqual(freeSlots([b("07:00", "08:00"), b("18:00", "19:00")], "09:00", "17:00", 60),
    [s("09:00", "17:00")]);
});

test("meetings across the day's edges clip it", () => {
  assert.deepEqual(freeSlots([b("08:00", "09:30"), b("16:30", "18:00")], "09:00", "17:00", 60),
    [s("09:30", "16:30")]);
});

test("a busy day has nothing", () => {
  assert.deepEqual(freeSlots([b("08:00", "12:00"), b("11:00", "18:00")], "09:00", "17:00", 15), []);
});

test("a long meeting swallows several short ones", () => {
  assert.deepEqual(freeSlots([b("10:00", "10:15"), b("9:00", "12:00"), b("11:00", "11:30"), b("10:30", "10:45")],
    "08:00", "13:00", 30), [s("08:00", "09:00"), s("12:00", "13:00")]);
});

test("the day can end at 24:00", () => {
  assert.deepEqual(freeSlots([b("20:00", "23:00")], "18:00", "24:00", 60), [s("18:00", "20:00"), s("23:00", "24:00")]);
});
