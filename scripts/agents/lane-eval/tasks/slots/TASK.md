# Booking offers times that are taken

Two people booking with `freeSlots` in `slots.js` reported it offering times
they're busy:

1. "I'm busy 09:00–10:00, 09:30–09:45 and 10:00–11:00. Looking for 15
   minutes between 09:00 and 12:00, it offered me 09:45–10:00."
2. "I'm busy 9:30–10:15 and 10:00–10:30. Looking for 30 minutes between
   9:00 and 12:00, it offered 09:00–10:00 and 10:15–12:00."

Find out why, fix it, and add tests to `slots.test.js` that would have
caught it. Its tests must keep passing. `node --test` runs them.
