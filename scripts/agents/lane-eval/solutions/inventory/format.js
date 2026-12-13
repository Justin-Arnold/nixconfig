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

// A category name, trimmed and lowercased; "-" is none (null).
export function toCategory(text) {
  const name = (text ?? "").trim().toLowerCase();
  if (name === "") throw new UsageError("a category needs a name");
  return name === "-" ? null : name;
}

export function money(n) {
  return n.toFixed(2);
}
