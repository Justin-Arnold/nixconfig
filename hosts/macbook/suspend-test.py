import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import suspend_battery as battery


class SuspendTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def idle(self, *states):
        # Never issue a real suspend. Each signal prompts another power check.
        commands = {
            "gdbus": "cat events",
            "busctl": "head -1 states; tail -n +2 states >rest; mv rest states",
            "sleep": "true",
            "systemctl": 'echo "$@"',
        }
        for name, script in commands.items():
            path = self.root / name
            path.write_text(f"#!{shutil.which('bash')}\n{script}\n")
            path.chmod(0o755)
        (self.root / "events").write_text("signal\n" * len(states))
        (self.root / "states").write_text("".join(f"b {state}\n" for state in states))
        return subprocess.check_output(
            ["bash", "-euo", "pipefail", Path(__file__).with_name("idle.sh")],
            cwd=self.root, text=True, timeout=5,
            env={"PATH": f"{self.root}:{os.environ['PATH']}"},
        ).strip()

    def test_idle(self):
        self.assertEqual(self.idle("false", "false"), "")
        self.assertEqual(self.idle("true", "true"), "suspend")
        self.assertEqual(self.idle("false", "true", "true", "true"), "suspend")
        self.assertEqual(self.idle("true", "false"), "")
        self.assertEqual(self.idle("unknown"), "")

    def test_battery(self):
        log = self.root / "history"
        (self.root / "capacity").write_text("75")
        (self.root / "energy_now").write_text("66000000")
        (self.root / "status").write_text("Discharging")
        with patch.multiple(battery, BATTERY=self.root, LOG=log, STATE=self.root / "state"), \
             patch.dict(os.environ, INVOCATION_ID="one", SERVICE_RESULT="success"), \
             patch.object(battery.time, "clock_gettime", side_effect=[100, 7300, 7400, 7500, 7600]):
            battery.record("before")
            self.assertIn("before 75% 66.000Wh", log.read_text())
            (self.root / "energy_now").write_text("63000000")
            battery.record("after")
            (self.root / "status").write_text("Charging")
            battery.record("after")
            os.environ["INVOCATION_ID"] = "two"
            battery.record("after")
            os.environ["SERVICE_RESULT"] = "exit-code"
            battery.record("after")
        _, paired, charging, stale, failed = log.read_text().splitlines()
        self.assertIn("elapsed=2:00:00 used=3.000Wh avg=1.50W", paired)
        self.assertNotIn("avg=", charging)
        self.assertIn("unpaired", stale)
        self.assertIn("result=exit-code", failed)
