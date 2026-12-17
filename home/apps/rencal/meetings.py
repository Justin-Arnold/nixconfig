"""Wayle's meeting button. One refresh per session, one watcher per bar."""

import hashlib
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit


def directory(variable, fallback):
    return Path(os.environ.get(variable) or Path.home() / fallback) / "wayle-meetings"


RUNTIME = directory("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
PRIVACY = directory("XDG_STATE_HOME", ".local/state") / "private"
ORDER = directory("XDG_CONFIG_HOME", ".config") / "priority.json"
MAX_AGE = 300


def write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(data, f)
    os.replace(f.name, path)


def read(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def clean(text):
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


# A conference entry point is explicitly marked as video by Google. In free
# text, match only meeting URLs. Never treat the first link in an invite as a call.
def video_url(url, conference=False):
    try:
        parsed = urlsplit(url)
        host, path = parsed.hostname, parsed.path
        if (parsed.scheme != "https" or not host or parsed.username is not None
                or parsed.port not in (None, 443) or "\\" in url
                or any(c.isspace() or not c.isprintable() for c in url)):
            return False
    except ValueError:
        return False
    if conference:
        return True
    return any(
        (host == domain or host.endswith("." + domain)) and re.match(pattern, path)
        for domain, pattern in (
            ("meet.google.com", r"/(?:[a-z]{3}-[a-z]{4}-[a-z]{3}|lookup/[^/]+)(?:/|$)"),
            ("zoom.us", r"/(?:j|s|w|my|wc)/[^/]+"),
            ("zoom.com", r"/(?:j|s|w|my|wc)/[^/]+"),
            ("teams.microsoft.com", r"/(?:l/meetup-join|meet)/.+"),
            ("teams.live.com", r"/meet/.+"),
            ("webex.com", r"/(?:[^/]+/)?(?:j\.php|meet/.+|join/.+)"),
            ("meet.jit.si", r"/[^/]+"),
            ("whereby.com", r"/[^/]+"),
            ("gotomeeting.com", r"/(?:join/)?[0-9]+"),
            ("slack.com", r"/huddle/.+"),
        )
    )


def join_link(event):
    conference = event.get("conference")
    if conference and video_url(conference, conference=True):
        return conference
    for field in event["fields"]:
        for match in re.finditer(r"""https://[^\s<>"']+""", html.unescape(field or "")):
            link = match.group().rstrip(").,;]}>")
            if video_url(link):
                return link


def fetch(previous):
    result = subprocess.run(["wayle-events"], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, check=True, timeout=105)
    data = json.loads(result.stdout)
    calls = []
    checked = {}
    failed = data["failed"]
    for calendar in data["calendars"]:
        slug = calendar["slug"]
        if calendar["events"] is None:
            failed += 1
            if slug in previous:
                checked[slug] = previous[slug]
            continue
        checked[slug] = calendar["checked"]
        for event in calendar["events"]:
            link = join_link(event)
            if link and event["end"] > event["start"]:
                calls.append({
                    "id": event["id"], "calendar": slug, "url": link,
                    "title": clean(event["title"] or "") or "Meeting",
                    "start": event["start"], "end": event["end"], "rank": event["rank"],
                })
    return {"calls": calls, "failed": failed, "checked": checked}


def refresh():
    path = RUNTIME / "agenda"
    previous = read(path, {}).get("checked", {})
    try:
        snapshot = fetch(previous)
    except (OSError, ValueError, subprocess.SubprocessError):
        snapshot = {"calls": [], "failed": 1, "checked": previous}
    # Replace the whole snapshot, including an empty day's events. A cancelled
    # call or a failed account must never leave a clickable link behind.
    write(path, snapshot)


def select(calls, now, priority):
    today = datetime.fromtimestamp(now).date()
    active = [c for c in calls if c["end"] > now and c["start"] <= now]
    future = [c for c in calls if c["start"] > now
              and datetime.fromtimestamp(c["start"]).date() == today]
    upcoming = min((c["start"] for c in future), default=None)
    if active and (upcoming is None or upcoming > now + 300):
        start = max(c["start"] for c in active)
        candidates = active
    else:
        start, candidates = upcoming, future

    order = {name: i for i, name in enumerate(priority)}
    def rank(c):
        return (c["rank"], order.get(c["calendar"], len(order)), c["calendar"], c["id"])

    group, ids, links = [], set(), set()
    for call in sorted((c for c in candidates if c["start"] == start), key=rank):
        if call["id"] not in ids and call["url"] not in links:
            group.append(call)
        ids.add(call["id"])
        links.add(call["url"])
    return group


def current(now):
    data = read(RUNTIME / "agenda", None)
    if data is None:
        return [], False
    checked = data["checked"]
    fresh = {slug for slug, stamp in checked.items() if 0 <= now - stamp <= MAX_AGE}
    calls = [c for c in data["calls"] if c["calendar"] in fresh]
    return select(calls, now, read(ORDER, [])), bool(data["failed"] or len(fresh) < len(checked))


def clock(ts):
    return datetime.fromtimestamp(ts).strftime("%-I:%M %p")


def label(group, partial, private, now):
    if not group:
        if partial:
            return {"text": "Calendar unavailable", "alt": "offline",
                    "tooltip": "Calendar updates failed. Retrying automatically."}
        return None
    call = group[0]
    title = "Meeting" if private else call["title"]
    minutes = (call["start"] - now + 59) // 60
    when = ("now" if minutes <= 0 else f"{minutes}m" if minutes < 60
            else clock(call["start"]))
    short = title if len(title) <= 26 else title[:25].rstrip() + "…"
    more = f" +{len(group) - 1}" if len(group) > 1 else ""
    warning = " ⚠" if partial else ""
    tip = f"{title} · {clock(call['start'])} – {clock(call['end'])}"
    if partial:
        tip += "\nSome calendars are unavailable"
    return {"text": f"{short} · {when}{more}{warning}", "tooltip": tip,
            "alt": "private" if private else "meeting"}


def fingerprint(group):
    return hashlib.sha256(json.dumps(group, sort_keys=True).encode()).hexdigest()


def watch():
    last = None
    while True:
        now = int(time.time())
        group, partial = current(now)
        display = label(group, partial, PRIVACY.exists(), now)
        # Wayle does not pass event IDs to click commands. Remember the
        # displayed occurrences, including their links, without exposing URLs.
        state = (fingerprint(group), display)
        if state != last:
            write(RUNTIME / "shown", state[0])
            print(json.dumps(display) if display else "0", flush=True)
            last = state
        time.sleep(1)


def join(picker):
    group, _ = current(int(time.time()))
    if not group or read(RUNTIME / "shown", None) != fingerprint(group):
        return
    choice = group[0]
    if picker:
        private = PRIVACY.exists()
        rows = []
        for i, call in enumerate(group, 1):
            title = "Meeting" if private else call["title"]
            rows.append(f"{i}. {title} · {clock(call['start'])} – {clock(call['end'])}")
        result = subprocess.run(
            ["vicinae", "dmenu", "--format", "data", "--navigation-title", "Join meeting",
             "--no-quick-look", "--no-metadata"],
            input="\n".join(rows) + "\n", text=True, stdout=subprocess.PIPE)
        row = result.stdout.rstrip("\n")
        if result.returncode or row not in rows:
            return
        choice = group[rows.index(row)]
    # The picker can stay open through a cancellation or handoff.
    if choice in current(int(time.time()))[0] and video_url(choice["url"], conference=True):
        subprocess.run(["xdg-open", choice["url"]], check=False)


def setup():
    data = json.loads(subprocess.check_output(["wayle-events", "calendars"]))
    calendars = sorted(data["calendars"], key=lambda c: c["slug"])
    if not calendars:
        sys.exit("Connect Google in renCal first, then run wayle-meetings setup.")
    for i, c in enumerate(calendars, 1):
        suffix = "" if c["writable"] else " (read only)"
        print(f"{i}. {clean(c['name'] or c['slug'])} · {clean(c['account'] or '')}{suffix}")
    answers = {str(i): c for i, c in enumerate(calendars, 1)}
    personal = answers.get(input("Personal calendar number for new events: ").strip())
    if not personal or not personal["writable"]:
        sys.exit("Choose a writable calendar. Nothing changed.")
    order = input("Priority for ties, highest first (space-separated numbers, optional): ").split()
    if any(n not in answers for n in order) or len(set(order)) != len(order):
        sys.exit("Use each calendar number at most once. Nothing changed.")
    subprocess.run(["wayle-events", "personal", personal["slug"]], check=True)
    write(ORDER, [answers[n]["slug"] for n in order])
    print("Reopen renCal to load the personal default. Wayle follows renCal's Default group.")


def toggle():
    if PRIVACY.exists():
        PRIVACY.unlink()
    else:
        write(PRIVACY, True)


if __name__ == "__main__":
    os.umask(0o077)
    actions = {"refresh": refresh, "watch": watch, "join": lambda: join(False),
               "pick": lambda: join(True), "privacy": toggle, "setup": setup}
    if len(sys.argv) != 2 or sys.argv[1] not in actions:
        sys.exit("Usage: wayle-meetings " + "|".join(actions))
    actions[sys.argv[1]]()
