// What list and report print, one line per entry, tab-separated.
import { money } from "./format.js";

const bySku = (a, b) => (a.sku < b.sku ? -1 : a.sku > b.sku ? 1 : 0);

export function listLines(items) {
  return [...items].sort(bySku)
    .map((item) => [item.sku, item.name, item.qty, money(item.price), item.category ?? "-"].join("\t"));
}

export function totals(items) {
  return {
    items: items.length,
    units: items.reduce((sum, item) => sum + item.qty, 0),
    value: items.reduce((sum, item) => sum + item.qty * item.price, 0),
  };
}

const line = (name, t) => ["category", name, t.items, t.units, money(t.value)].join("\t");

export function reportLines(items) {
  const names = [...new Set(items.map((item) => item.category).filter((c) => c != null))].sort();
  const lines = names.map((name) => line(name, totals(items.filter((item) => item.category === name))));
  const none = items.filter((item) => item.category == null);
  if (none.length > 0) lines.push(line("-", totals(none)));
  const all = totals(items);
  return [...lines, `items\t${all.items}`, `units\t${all.units}`, `value\t${money(all.value)}`];
}
