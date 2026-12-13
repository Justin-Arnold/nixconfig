#!/usr/bin/env node
// A small inventory: node cli.js [--file <path>] <command> ...
//
//   add <sku> <name> <qty> <price>
//   remove <sku>
//   list
//   report
//
// The file is INVENTORY_FILE, or inventory.json here, unless --file names
// another. Exit status 1 is a mistake in what was typed, 2 a file it can't
// use.
import { load, save, StoreError } from "./store.js";
import { listLines, reportLines } from "./report.js";
import { toCount, toPrice, UsageError } from "./format.js";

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

function run(argv) {
  const { file, command, rest } = parseArgs(argv);
  const data = load(file);
  switch (command) {
    case "add": {
      const [sku, name, qty, price] = rest;
      if (rest.length !== 4) throw new UsageError("usage: add <sku> <name> <qty> <price>");
      if (data.items.some((item) => item.sku === sku)) throw new UsageError(`${sku} is already there`);
      data.items.push({ sku, name, qty: toCount(qty), price: toPrice(price) });
      save(file, data);
      return [];
    }
    case "remove": {
      const [sku] = rest;
      const index = data.items.findIndex((item) => item.sku === sku);
      if (index === -1) throw new UsageError(`no item ${sku}`);
      data.items.splice(index, 1);
      save(file, data);
      return [];
    }
    case "list":
      return listLines(data.items);
    case "report":
      return reportLines(data.items);
    default:
      throw new UsageError("commands: add, remove, list, report");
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
