// Reading what was typed, and writing money.

export class UsageError extends Error {}

export function toCount(text) {
  const n = Number(text);
  if (text === "" || !Number.isInteger(n) || n < 0) throw new UsageError(`not a count: ${text}`);
  return n;
}

export function toPrice(text) {
  const n = Number(text);
  if (text === "" || !Number.isFinite(n) || n < 0) throw new UsageError(`not a price: ${text}`);
  return n;
}

export function money(n) {
  return n.toFixed(2);
}
