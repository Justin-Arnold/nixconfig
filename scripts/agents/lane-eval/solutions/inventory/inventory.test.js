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
  assert.equal(run("list"), "A-1\tanchor\t2\t3.00\t-\nB-2\tbolt\t10\t0.25\t-\n");
  assert.equal(run("report"), "category\t-\t2\t12\t8.50\nitems\t2\nunits\t12\nvalue\t8.50\n");
});

test("removes", () => {
  const run = inventory();
  run("add", "A-1", "anchor", "2", "3");
  run("remove", "A-1");
  assert.equal(run("list"), "");
});

test("groups by category", () => {
  const run = inventory();
  run("add", "B-2", "bolt", "10", "0.25", "--category", "Tools");
  run("add", "A-1", "anchor", "2", "3");
  assert.equal(run("list", "--category", "tools"), "B-2\tbolt\t10\t0.25\ttools\n");
  assert.equal(run("report"), "category\ttools\t1\t10\t2.50\ncategory\t-\t1\t2\t6.00\nitems\t2\nunits\t12\nvalue\t8.50\n");
  assert.equal(run("recategorize", "tools", "-"), "moved 1\n");
});
