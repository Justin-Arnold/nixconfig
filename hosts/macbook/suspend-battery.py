"""Keep a pre-suspend reading even if the next wake is a cold boot."""
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

BATTERY = Path("/sys/class/power_supply/macsmc-battery")
STATE = Path("/run/suspend-battery.json")
LOG = Path("/var/log/suspend-battery.log")


def sample():
    # CLOCK_BOOTTIME includes suspend and is independent of wall-clock corrections.
    return {
        "time": time.clock_gettime(time.CLOCK_BOOTTIME),
        "energy": int((BATTERY / "energy_now").read_text()) / 1_000_000,
        "capacity": int((BATTERY / "capacity").read_text()),
        "status": (BATTERY / "status").read_text().strip(),
        "invocation": os.environ["INVOCATION_ID"],
    }


def summary(start, end):
    elapsed = end["time"] - start["time"]
    if end["invocation"] != start["invocation"] or elapsed <= 0:
        return "unpaired"
    minutes, seconds = divmod(int(elapsed), 60)
    duration = f"elapsed={minutes // 60}:{minutes % 60:02}:{seconds:02}"
    if start["status"] != "Discharging" or end["status"] != "Discharging":
        return duration
    used = start["energy"] - end["energy"]
    if used < 0:
        return f"{duration} energy-increased"
    return f"{duration} used={used:.3f}Wh avg={used * 3600 / elapsed:.2f}W"


def record(phase):
    reading = sample()
    line = (f"{datetime.now().astimezone().isoformat(timespec='seconds')} "
            f"{phase} {reading['capacity']}% {reading['energy']:.3f}Wh "
            f"{reading['status']} kernel={os.uname().release}")
    if phase == "before":
        STATE.write_text(json.dumps(reading))
    elif os.environ["SERVICE_RESULT"] != "success":
        line += f" result={os.environ['SERVICE_RESULT']}"
    elif STATE.exists():
        line += " " + summary(json.loads(STATE.read_text()), reading)
    else:
        line += " unpaired"

    # A flat battery can leave us with only the first line.
    with LOG.open("a") as log:
        print(line, file=log, flush=True)
        os.fsync(log.fileno())


if __name__ == "__main__":
    record(sys.argv[1])
