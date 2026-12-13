// Free time in a day, for booking.
//
// freeSlots(busy, dayStart, dayEnd, minMinutes) takes busy intervals as
// { start, end } in "H:MM" or "HH:MM", and returns the free ones inside the
// day that last at least minMinutes, as { start, end } in "HH:MM", in order.

export function toMinutes(time) {
  const match = /^(\d{1,2}):(\d{2})$/.exec(time);
  if (!match) throw new RangeError(`not a time: ${time}`);
  const hours = Number(match[1]);
  const minutes = Number(match[2]);
  if (hours > 24 || minutes > 59 || (hours === 24 && minutes > 0)) throw new RangeError(`not a time: ${time}`);
  return hours * 60 + minutes;
}

export function toTime(minutes) {
  const hours = Math.floor(minutes / 60);
  return `${String(hours).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
}

// The busy intervals in minutes, in order, with overlapping ones joined.
// Sorted as minutes: as text, "10:00" comes before "9:30". And a meeting
// inside another mustn't shorten it.
export function mergeBusy(busy) {
  const intervals = busy.map(({ start, end }) => ({ start: toMinutes(start), end: toMinutes(end) }));
  intervals.sort((a, b) => a.start - b.start);
  const merged = [];
  for (const { start, end } of intervals) {
    const last = merged[merged.length - 1];
    if (last && start <= last.end) {
      last.end = Math.max(last.end, end);
    } else {
      merged.push({ start, end });
    }
  }
  return merged;
}

export function freeSlots(busy, dayStart, dayEnd, minMinutes) {
  const from = toMinutes(dayStart);
  const to = toMinutes(dayEnd);
  const slots = [];
  let cursor = from;
  for (const interval of mergeBusy(busy)) {
    if (interval.end <= from || interval.start >= to) continue;
    if (interval.start - cursor >= minMinutes) {
      slots.push({ start: toTime(cursor), end: toTime(interval.start) });
    }
    cursor = Math.max(cursor, interval.end);
  }
  if (to - cursor >= minMinutes) slots.push({ start: toTime(cursor), end: toTime(to) });
  return slots;
}
