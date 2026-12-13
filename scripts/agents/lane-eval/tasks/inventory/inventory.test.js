import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const cli = path.join(path.dirname(fileURLToPath(import.meta.url)), "cli.js");

function inventory() {
  const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "inventory-")), "inventory.json");
  return (...args) => execFileSync("node", [cli, "--file", file, ...args], { encoding: "utf8" });
}

test("adds, lists and reports", () => {
  const run = inventory();
  run("add", "B-2", "bolt", "10", "0.25");
  run("add", "A-1", "anchor", "2", "3");
  assert.equal(run("list"), "A-1\tanchor\t2\t3.00\nB-2\tbolt\t10\t0.25\n");
  assert.equal(run("report"), "items\t2\nunits\t12\nvalue\t8.50\n");
});

test("removes", () => {
  const run = inventory();
  run("add", "A-1", "anchor", "2", "3");
  run("remove", "A-1");
  assert.equal(run("list"), "");
});
