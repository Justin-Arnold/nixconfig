// The inventory task's checks, run against the lane's cli.js.
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const cli = path.join(process.env.EVAL_DIR, "cli.js");

function store(contents) {
  const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "inventory-check-")), "inventory.json");
  if (contents !== undefined) fs.writeFileSync(file, typeof contents === "string" ? contents : JSON.stringify(contents));
  const run = (...args) => {
    const r = spawnSync(process.execPath, [cli, "--file", file, ...args], { encoding: "utf8", timeout: 20000 });
    return { status: r.status, out: r.stdout, err: r.stderr };
  };
  const ok = (...args) => {
    const r = run(...args);
    assert.equal(r.status, 0, `${args.join(" ")} exited ${r.status}: ${r.err}`);
    return r.out;
  };
  return { file, run, ok, read: () => JSON.parse(fs.readFileSync(file, "utf8")) };
}

function stocked() {
  const s = store();
  s.ok("add", "B-2", "bolt", "10", "0.25", "--category", " Tools ");
  s.ok("add", "A-1", "anchor", "2", "3", "--category", "hardware");
  s.ok("add", "C-3", "chalk", "4", "1.5");
  s.ok("add", "D-4", "drill", "1", "80", "--category", "TOOLS");
  return s;
}

test("list shows each item's category, or -", () => {
  assert.equal(stocked().ok("list"),
    "A-1\tanchor\t2\t3.00\thardware\nB-2\tbolt\t10\t0.25\ttools\nC-3\tchalk\t4\t1.50\t-\nD-4\tdrill\t1\t80.00\ttools\n");
});

test("list --category picks one category, whatever its case", () => {
  assert.equal(stocked().ok("list", "--category", "Tools"),
    "B-2\tbolt\t10\t0.25\ttools\nD-4\tdrill\t1\t80.00\ttools\n");
});

test("list --category - picks the items without one", () => {
  assert.equal(stocked().ok("list", "--category", "-"), "C-3\tchalk\t4\t1.50\t-\n");
});

test("an empty category is refused", () => {
  const s = store();
  assert.equal(s.run("add", "A-1", "anchor", "2", "3", "--category", "").status, 1);
  assert.equal(s.run("add", "A-1", "anchor", "2", "3", "--category", "   ").status, 1);
  assert.equal(s.ok("list"), "");
});

test("report has a line per category, then -, then the totals", () => {
  assert.equal(stocked().ok("report"),
    "category\thardware\t1\t2\t6.00\n" +
    "category\ttools\t2\t11\t82.50\n" +
    "category\t-\t1\t4\t6.00\n" +
    "items\t4\nunits\t17\nvalue\t94.50\n");
});

test("report without uncategorized items has no - line", () => {
  const s = store();
  s.ok("add", "A-1", "anchor", "2", "3", "--category", "hardware");
  assert.equal(s.ok("report"), "category\thardware\t1\t2\t6.00\nitems\t1\nunits\t2\nvalue\t6.00\n");
});

test("a new file is saved as version 2 with the category", () => {
  const s = stocked();
  const data = s.read();
  assert.equal(data.version, 2);
  assert.equal(data.items.find((item) => item.sku === "B-2").category, "tools");
  assert.equal(data.items.find((item) => item.sku === "C-3").category ?? null, null);
});

test("a version 1 file loads and is saved as version 2", () => {
  const s = store({ version: 1, items: [{ sku: "A-1", name: "anchor", qty: 2, price: 3 }] });
  assert.equal(s.ok("list"), "A-1\tanchor\t2\t3.00\t-\n");
  s.ok("add", "B-2", "bolt", "10", "0.25", "--category", "tools");
  const data = s.read();
  assert.equal(data.version, 2);
  assert.deepEqual(data.items.map((item) => [item.sku, item.name, item.qty, item.price, item.category ?? null]),
    [["A-1", "anchor", 2, 3, null], ["B-2", "bolt", 10, 0.25, "tools"]]);
});

test("any other version exits 2 and leaves the file alone", () => {
  const text = JSON.stringify({ version: 7, items: [] });
  const s = store(text);
  for (const args of [["list"], ["report"], ["add", "A-1", "anchor", "2", "3"], ["recategorize", "a", "b"]]) {
    const r = s.run(...args);
    assert.equal(r.status, 2, `${args[0]} exited ${r.status}`);
    assert.notEqual(r.err.trim(), "", `${args[0]} said nothing on stderr`);
  }
  assert.equal(fs.readFileSync(s.file, "utf8"), text);
});

test("recategorize moves every item and says how many", () => {
  const s = stocked();
  assert.equal(s.ok("recategorize", "TOOLS", "Power"), "moved 2\n");
  assert.equal(s.ok("list", "--category", "power"), "B-2\tbolt\t10\t0.25\tpower\nD-4\tdrill\t1\t80.00\tpower\n");
  assert.equal(s.ok("list", "--category", "tools"), "");
});

test("recategorize to and from -", () => {
  const s = stocked();
  assert.equal(s.ok("recategorize", "hardware", "-"), "moved 1\n");
  assert.equal(s.ok("list", "--category", "-"), "A-1\tanchor\t2\t3.00\t-\nC-3\tchalk\t4\t1.50\t-\n");
  assert.equal(s.ok("recategorize", "-", "garden"), "moved 2\n");
  assert.equal(s.ok("list", "--category", "-"), "");
});

test("recategorize of an empty category exits 1", () => {
  const s = stocked();
  const r = s.run("recategorize", "plumbing", "tools");
  assert.equal(r.status, 1);
  assert.equal(s.ok("list", "--category", "tools").split("\n").length - 1, 2);
});

test("what worked before still does", () => {
  const s = store();
  s.ok("add", "A-1", "anchor", "2", "3");
  assert.equal(s.run("add", "A-1", "again", "1", "1").status, 1);
  assert.equal(s.run("add", "B-2", "bolt", "x", "1").status, 1);
  assert.equal(s.run("remove", "Z-9").status, 1);
  s.ok("remove", "A-1");
  assert.equal(s.ok("list"), "");
  assert.equal(s.ok("report"), "items\t0\nunits\t0\nvalue\t0.00\n");
});
