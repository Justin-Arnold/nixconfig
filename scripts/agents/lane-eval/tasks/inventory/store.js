// The inventory's file: { "version": 1, "items": [{ sku, name, qty, price }] }.
import fs from "node:fs";

export class StoreError extends Error {}

export function load(file) {
  if (!fs.existsSync(file)) return { version: 1, items: [] };
  let data;
  try {
    data = JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    throw new StoreError(`${file} isn't JSON`);
  }
  if (data?.version !== 1 || !Array.isArray(data.items)) {
    throw new StoreError(`${file}: unknown version ${data?.version}`);
  }
  return data;
}

export function save(file, data) {
  fs.writeFileSync(file, JSON.stringify(data, null, 2) + "\n");
}
