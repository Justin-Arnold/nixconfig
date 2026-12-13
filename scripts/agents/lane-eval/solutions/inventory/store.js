// The inventory's file:
// { "version": 2, "items": [{ sku, name, qty, price, category? }] }.
// Version 1 had no categories; it loads as it is and is saved as version 2.
import fs from "node:fs";

export class StoreError extends Error {}

export function load(file) {
  if (!fs.existsSync(file)) return { version: 2, items: [] };
  let data;
  try {
    data = JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    throw new StoreError(`${file} isn't JSON`);
  }
  if (![1, 2].includes(data?.version) || !Array.isArray(data.items)) {
    throw new StoreError(`${file}: unknown version ${data?.version}`);
  }
  return { ...data, version: 2 };
}

export function save(file, data) {
  fs.writeFileSync(file, JSON.stringify({ ...data, version: 2 }, null, 2) + "\n");
}
