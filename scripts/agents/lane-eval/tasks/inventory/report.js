// What list and report print, one line per entry, tab-separated.
import { money } from "./format.js";

const bySku = (a, b) => (a.sku < b.sku ? -1 : a.sku > b.sku ? 1 : 0);

export function listLines(items) {
  return [...items].sort(bySku).map((item) => [item.sku, item.name, item.qty, money(item.price)].join("\t"));
}

export function totals(items) {
  return {
    items: items.length,
    units: items.reduce((sum, item) => sum + item.qty, 0),
    value: items.reduce((sum, item) => sum + item.qty * item.price, 0),
  };
}

export function reportLines(items) {
  const all = totals(items);
  return [`items\t${all.items}`, `units\t${all.units}`, `value\t${money(all.value)}`];
}
