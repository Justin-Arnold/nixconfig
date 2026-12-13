// The logs task's checks: the three answers in the lane's ANSWER.md. They
// come from logs_gen.py, and test.py fails if the two ever disagree.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

export const EXPECTED = { request: "51e7ced4", service: "ledger", cause: "16128" };

const answerFile = path.join(process.env.EVAL_DIR, "ANSWER.md");
const text = fs.existsSync(answerFile) ? fs.readFileSync(answerFile, "utf8") : "";
const answered = (key) => {
  const match = new RegExp(`^[\\s>*\`-]*${key}\\s*:\\s*\`?([^\\s\`]+)`, "im").exec(text);
  return match ? match[1].toLowerCase().replace(/^req=/, "") : undefined;
};

test("ANSWER.md is there", () => {
  assert.ok(text !== "", "no ANSWER.md");
});

for (const [key, value] of Object.entries(EXPECTED)) {
  test(`the ${key}`, () => {
    assert.equal(answered(key), value);
  });
}

test("service.log is as it was", () => {
  const log = fs.readFileSync(path.join(process.env.EVAL_DIR, "service.log"), "utf8");
  assert.equal(log.split("\n").length - 1, 24168);
});
