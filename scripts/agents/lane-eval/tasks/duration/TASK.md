# Parse durations

`duration.js` turns seconds into text with `formatDuration`. Add the other
direction: `parseDuration(text)`, exported from the same file, which returns
a whole number of seconds.

It accepts:

- parts made of a number and a unit: `w` (weeks), `d` (days), `h` (hours),
  `m` (minutes) and `s` (seconds), in that order, each at most once, with or
  without spaces between the parts: `1h30m`, `1h 30m`, `2d`, `1w 2d 3h`;
- units in either case: `1H30M`;
- a decimal number on any part: `1.5h` is 5400, and the result is rounded to
  the nearest second;
- a bare number, which is seconds: `45`;
- spaces before and after.

Anything else throws a `RangeError`: an empty string, a negative or missing
number, an unknown unit, units out of order or repeated (`30m1h`, `1h1h`), or
anything left over (`1h30`).

`parseDuration(formatDuration(n))` returns `n` for every whole `n >= 0`.

Keep `formatDuration` as it is, and add tests for `parseDuration` to
`duration.test.js`. `node --test` runs them.
