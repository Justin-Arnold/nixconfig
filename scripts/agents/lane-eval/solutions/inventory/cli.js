#!/usr/bin/env node
// A small inventory: node cli.js [--file <path>] <command> ...
//
//   add <sku> <name> <qty> <price> [--category <name>]
//   remove <sku>
//   list [--category <name>]
//   report
//   recategorize <old> <new>
//
// The file is INVENTORY_FILE, or inventory.json here, unless --file names
// another. Exit status 1 is a mistake in what was typed, 2 a file it can't
// use. A category of - means none.
import { load, save, StoreError } from "./store.js";
import { listLines, reportLines } from "./report.js";
import { toCategory, toCount, toPrice, UsageError } from "./format.js";

function parseArgs(argv) {
  const args = [...argv];
  let file = process.env.INVENTORY_FILE || "inventory.json";
  if (args[0] === "--file") {
    if (!args[1]) throw new UsageError("--file needs a path");
    file = args[1];
    args.splice(0, 2);
  }
  return { file, command: args[0], rest: args.slice(1) };
}

// "--category <name>" at the end of rest, if it's there.
function takeCategory(rest) {
  const at = rest.indexOf("--category");
  if (at === -1) return { rest, category: undefined };
  if (at !== rest.length - 2) throw new UsageError("--category <name> comes last");
  return { rest: rest.slice(0, at), category: rest[at + 1] };
}

const sameCategory = (item, category) => (item.category ?? null) === category;

function run(argv) {
  const { file, command, rest: args } = parseArgs(argv);
  const data = load(file);
  switch (command) {
    case "add": {
      const { rest, category } = takeCategory(args);
      if (rest.length !== 4) throw new UsageError("usage: add <sku> <name> <qty> <price> [--category <name>]");
      const [sku, name, qty, price] = rest;
      if (data.items.some((item) => item.sku === sku)) throw new UsageError(`${sku} is already there`);
      const item = { sku, name, qty: toCount(qty), price: toPrice(price) };
      if (category !== undefined) {
        const named = toCategory(category);
        if (named === null) throw new UsageError("an item's category can't be -");
        item.category = named;
      }
      data.items.push(item);
      save(file, data);
      return [];
    }
    case "remove": {
      const [sku] = args;
      const index = data.items.findIndex((item) => item.sku === sku);
      if (index === -1) throw new UsageError(`no item ${sku}`);
      data.items.splice(index, 1);
      save(file, data);
      return [];
    }
    case "list": {
      const { rest, category } = takeCategory(args);
      if (rest.length !== 0) throw new UsageError("usage: list [--category <name>]");
      if (category === undefined) return listLines(data.items);
      const wanted = toCategory(category);
      return listLines(data.items.filter((item) => sameCategory(item, wanted)));
    }
    case "report":
      return reportLines(data.items);
    case "recategorize": {
      if (args.length !== 2) throw new UsageError("usage: recategorize <old> <new>");
      const [from, to] = args.map(toCategory);
      const moving = data.items.filter((item) => sameCategory(item, from));
      if (moving.length === 0) throw new UsageError(`no items in ${args[0]}`);
      for (const item of moving) {
        if (to === null) delete item.category;
        else item.category = to;
      }
      save(file, data);
      return [`moved ${moving.length}`];
    }
    default:
      throw new UsageError("commands: add, remove, list, report, recategorize");
  }
}

try {
  for (const line of run(process.argv.slice(2))) console.log(line);
} catch (error) {
  if (error instanceof UsageError) {
    console.error(error.message);
    process.exit(1);
  }
  if (error instanceof StoreError) {
    console.error(error.message);
    process.exit(2);
  }
  throw error;
}
