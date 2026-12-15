import json
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import meetings as m


TEN = int(datetime(2026, 12, 15, 10).timestamp())
MEET = "https://meet.google.com/abc-defg-hij"
ZOOM = "https://us02web.zoom.us/j/123?pwd=secret&from=web"


def call(name, start=TEN, calendar="work", rank=0, url=MEET):
    return dict(id=name, title=name, start=start, end=start + 1800,
                calendar=calendar, rank=rank, url=url)


class Schedule(unittest.TestCase):
    def test_only_join_links(self):
        self.assertEqual(m.join_link(dict(conference=MEET, fields=[ZOOM])), MEET)
        self.assertEqual(m.join_link(dict(fields=[None, "Notes", f"({ZOOM.replace('&', '&amp;')})."])), ZOOM)
        for url in ["https://example.org", "https://zoom.us.example.org/j/123",
                    "https://zoom.us@other.org/j/123", "file:///tmp", "https://meet.google.com/"]:
            self.assertIsNone(m.join_link(dict(fields=[url])))
        self.assertIsNone(m.join_link(dict(conference="javascript:void(0)", fields=[])))

    def test_day_boundary_and_handoff(self):
        first = call("Standup")
        second = call("Review", TEN + 1800)
        later = call("Planning", TEN + 4 * 3600)
        midnight = TEN - 10 * 3600
        self.assertEqual(m.select([first], midnight - 1, []), [])
        self.assertEqual(m.select([first], midnight, []), [first])
        self.assertEqual(m.select([first, second], TEN + 1499, []), [first])
        self.assertEqual(m.select([first, second], TEN + 1500, []), [second])
        self.assertEqual(m.select([first, later], TEN + 1799, []), [first])
        self.assertEqual(m.select([first, later], TEN + 1800, []), [later])
        self.assertEqual(m.select([first], TEN + 1800, []), [])

    def test_rsvp_then_priority_and_duplicate_copies(self):
        home = call("A", calendar="home", rank=2)
        work = call("A")
        other = call("B", calendar="home", url=ZOOM)
        order = ["home", "work"]
        self.assertEqual(m.select([home, work, other], TEN, order), [other, work])
        other["rank"] = 1
        self.assertEqual(m.select([home, work, other], TEN, order), [work, other])
        self.assertEqual(m.select([home, other], TEN, order), [other, home])
        self.assertEqual(m.select([home, call("Later", TEN + 3600)], TEN, order), [home])

    def test_privacy_and_warning(self):
        group = [call("Sensitive"), call("Other", url=ZOOM)]
        now = TEN - 300
        public = m.label(group, False, False, now)
        self.assertEqual(public["text"], "Sensitive · 5m +1")
        private = m.label(group, True, True, now)
        self.assertEqual(private["text"], "Meeting · 5m +1 ⚠")
        self.assertNotIn("Sensitive", str(private))
        self.assertNotIn(MEET, str(public))
        self.assertIsNone(m.label([], False, False, now))
        self.assertEqual(m.label([], True, True, now)["text"], "Calendar unavailable")


class Session(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.enterContext(patch.multiple(m, RUNTIME=root / "run", PRIVACY=root / "state/private",
                                         ORDER=root / "config/order"))
        self.enterContext(patch("meetings.time.time", return_value=TEN))
        self.run_command = self.enterContext(patch("meetings.subprocess.run"))

    def refresh(self, work, home):
        reply = dict(failed=0, calendars=[
            dict(slug="work", checked=TEN, events=work),
            dict(slug="home", checked=TEN, events=home),
        ])
        self.run_command.return_value.stdout = json.dumps(reply)
        m.refresh()
        self.run_command.reset_mock()

    def test_failed_calendar_loses_links_and_recovers(self):
        work = dict(call("Work"), fields=[MEET])
        home = dict(call("Home"), fields=[ZOOM])
        self.refresh([work], [home])
        self.assertEqual(len(m.current(TEN)[0]), 2)
        self.refresh(None, [home])
        self.assertEqual(m.current(TEN), ([call("Home", calendar="home", url=ZOOM)], True))
        self.assertNotIn(MEET, (m.RUNTIME / "agenda").read_text())
        self.assertEqual(m.current(TEN + m.MAX_AGE + 1), ([], True))
        self.refresh([work], [])
        self.assertEqual(m.current(TEN), ([call("Work")], False))
        self.refresh([dict(work, fields=[])], [])
        self.assertEqual(m.current(TEN), ([], False))
        self.run_command.side_effect = subprocess.TimeoutExpired("wayle-events", 105)
        m.refresh()
        self.assertEqual(m.current(TEN), ([], True))

    def test_click_guard_and_private_picker(self):
        self.refresh([dict(call("Work"), fields=[MEET])], [dict(call("Home"), fields=[ZOOM])])
        m.write(m.ORDER, ["work"])
        m.write(m.RUNTIME / "shown", m.fingerprint(m.current(TEN)[0]))
        m.join(False)
        self.run_command.assert_called_once_with(["xdg-open", MEET], check=False)
        m.toggle()

        def choose(args, **kwargs):
            if args[0] == "vicinae":
                rows = kwargs["input"].splitlines()
                self.assertNotIn("Work", rows[0])
                self.assertNotIn("Home", rows[1])
                return subprocess.CompletedProcess(args, 0, stdout=rows[1] + "\n")

        self.run_command.side_effect = choose
        m.join(True)
        self.run_command.assert_called_with(["xdg-open", ZOOM], check=False)
        m.toggle()
        self.assertFalse(m.PRIVACY.exists())
        self.run_command.side_effect = None
        self.refresh([dict(call("Work"), fields=[ZOOM])], [])
        m.join(False)
        self.run_command.assert_not_called()

    def test_personal_default_and_meeting_priority_are_independent(self):
        calendars = [dict(slug=slug, account=None, name=slug, writable=True)
                     for slug in ["work", "home"]]
        with patch("subprocess.check_output", return_value=json.dumps(dict(calendars=calendars))), \
                patch("builtins.input", side_effect=["1", "2 1"]), patch("builtins.print"):
            m.setup()
        self.run_command.assert_called_once_with(["wayle-events", "personal", "home"], check=True)
        self.assertEqual(m.read(m.ORDER, []), ["work", "home"])
