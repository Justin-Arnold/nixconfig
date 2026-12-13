// Durations as text, for a reminder's "in 1h 30m".

export const UNITS = [
  ["w", 7 * 24 * 3600],
  ["d", 24 * 3600],
  ["h", 3600],
  ["m", 60],
  ["s", 1],
];

// 5400 -> "1h 30m", 0 -> "0s".
export function formatDuration(seconds) {
  if (!Number.isInteger(seconds) || seconds < 0) {
    throw new RangeError(`not a whole number of seconds: ${seconds}`);
  }
  if (seconds === 0) return "0s";
  const parts = [];
  let left = seconds;
  for (const [unit, size] of UNITS) {
    const count = Math.floor(left / size);
    if (count > 0) {
      parts.push(`${count}${unit}`);
      left -= count * size;
    }
  }
  return parts.join(" ");
}

const NUMBER = /^\d+(?:\.\d+)?$/;
const PART = /^(\d+(?:\.\d+)?)([a-z])/i;

// "1h 30m" -> 5400, "45" -> 45.
export function parseDuration(text) {
  if (typeof text !== "string") throw new RangeError(`not text: ${text}`);
  const trimmed = text.trim();
  if (trimmed === "") throw new RangeError("no duration");
  if (NUMBER.test(trimmed)) return Math.round(Number(trimmed));
  let rest = trimmed;
  let total = 0;
  let last = -1;
  while (rest !== "") {
    const match = PART.exec(rest);
    if (!match) throw new RangeError(`can't read ${JSON.stringify(rest)}`);
    const index = UNITS.findIndex(([unit]) => unit === match[2].toLowerCase());
    if (index === -1) throw new RangeError(`unknown unit ${match[2]}`);
    if (index <= last) throw new RangeError(`${match[2]} is out of order or repeated`);
    last = index;
    total += Number(match[1]) * UNITS[index][1];
    rest = rest.slice(match[0].length).trimStart();
  }
  return Math.round(total);
}
