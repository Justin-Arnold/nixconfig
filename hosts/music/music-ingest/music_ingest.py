#!/usr/bin/env python3
"""music-ingest: file what slskd downloads into the music library.

`run` (the timer, every 10 minutes):
  1. Checks that LIBRARY is really the NAS (an NFS mount with a
     .music-library file in it) and takes the lock that manual `music-beet`
     runs share.
  2. Picks finished downloads from DOWNLOADS: files that haven't changed for
     SETTLE_MINUTES and aren't partial. An album folder is taken only when
     all of it is finished. Songs Explo asked for, found by name in its
     log, are taken one at a time.
  3. Moves them into a work folder of the run's own, and checks each audio
     file (flac -t, or ffprobe for other formats). Anything that isn't audio
     goes to MEDIA/Unsorted.
  4. Imports them with beets: Explo's songs and lone files as singletons,
     everything else as albums. beets tags them from MusicBrainz and files
     them into the library, and the qualitywins plugin applies the
     duplicate rules.
  5. Sends what's left to MEDIA/music-review: unmatched/ for what beets
     couldn't match, skipped/ for worse copies of what the library has,
     corrupt/ and extras/. Nothing is deleted.
  6. Writes a report in its run folder, STATE/runs/<run>/report.json, asks
     Navidrome to scan if anything was filed, asks for explo-rebuild if
     songs Explo fetched were filed, and tells Kuma.
  Each run first removes the folders in music-review that have been empty
  for SETTLE_MINUTES, so every folder there holds something to review, and
  the run folders older than KEEP_RUNS_DAYS that hold only their report.
`index`: adds the library as it stands to beets, in place, without
  changing a file, so duplicates are checked against it. It runs once,
  before the first `run`.
`digest` (weekly): an Alerta alert while anything waits in music-review,
  cleared when nothing does.

Environment: DOWNLOADS, STATE, LIBRARY, MEDIA, BEET, BEETS_CONFIG,
BEETS_INDEX_CONFIG, SETTLE_MINUTES, EXPLO_UNIT, NAVIDROME_URL, ALERTA_URL,
and CREDENTIALS_DIRECTORY with any of kuma-push-url, navidrome-login
("user:password") and alerta-key. Each credential is optional.
"""

import datetime
import fcntl
import hashlib
import json
import os
import pathlib
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

AUDIO = {".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".aiff", ".aif", ".wma", ".ape", ".wv", ".alac"}
PARTIAL_SUFFIXES = (".part", ".partial", ".tmp", ".incomplete", ".crdownload")
SENTINEL = ".music-library"
REVIEW = "music-review"
KEEP_RUNS_DAYS = 30


# -- small pure helpers (tested) ---------------------------------------------

def is_audio(path):
    return pathlib.Path(path).suffix.lower() in AUDIO


def is_partial(name):
    """A file still being written, or a temporary or hidden one."""
    return name.startswith(".") or name.lower().endswith(PARTIAL_SUFFIXES)


def fstype_of(path, mounts):
    """The filesystem type of the mount holding path, from /proc/mounts text."""
    best, kind = "", None
    path = os.path.normpath(path)
    for line in mounts.splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        point = fields[1].replace("\\040", " ")
        if (path == point or path.startswith(point.rstrip("/") + "/")) and len(point) > len(best):
            best, kind = point, fields[2]
    return kind


LOGFMT_FILE = re.compile(r'file=("(?:[^"\\]|\\.)*"|\S+)')


def explo_names(journal):
    """Basenames of the files Explo's log says slskd downloaded for it."""
    names = set()
    for line in journal.splitlines():
        if "file downloaded successfully" not in line:
            continue
        match = LOGFMT_FILE.search(line)
        if not match:
            continue
        value = match.group(1)
        if value.startswith('"'):
            try:
                value = json.loads(value)
            except ValueError:
                value = value.strip('"').replace("\\\\", "\\")
        name = re.split(r"[\\/]", value)[-1]
        if name:
            names.add(name)
    return names


def parse_import_log(lines):
    """beets' import log lines ("skip /a; /b") as (status, [paths])."""
    entries = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("import started"):
            continue
        status, _, rest = line.partition(" ")
        if status in ("skip", "asis", "duplicate-skip", "duplicate-keep", "duplicate-replace"):
            entries.append((status, [p for p in rest.split("; ") if p]))
    return entries


def leftover_reason(path, entries, decisions):
    """Why an audio file is still in the work folder after the import."""
    path = os.path.normpath(path)
    for d in decisions:
        if d.get("action") == "skipped" and os.path.normpath(d.get("path", "")) == path:
            return "skipped"
    for status, paths in entries:
        if status in ("duplicate-skip", "duplicate-keep"):
            for p in paths:
                p = os.path.normpath(p)
                if path == p or path.startswith(p + os.sep):
                    return "skipped"
    return "unmatched"


def plan(groups, now, settle_seconds, explo):
    """What to take from the downloads.

    groups maps a top-level folder name ("" for loose files) to a list of
    (relative path, mtime). Returns (kind, folder, [relative paths]) with
    kind "album", "single" or "other". An album folder is taken only once
    every file in it is settled; Explo's songs are taken one at a time.
    """
    batches = []
    for folder, files in sorted(groups.items()):
        partial = any(is_partial(os.path.basename(rel)) for rel, _ in files)
        settled = [rel for rel, mtime in files if now - mtime >= settle_seconds and not is_partial(os.path.basename(rel))]
        audio = [rel for rel in settled if is_audio(rel)]
        from_explo = [rel for rel in audio if os.path.basename(rel) in explo]
        if folder == "" or partial or len(settled) < len(files):
            # Loose files, or a folder still arriving: only songs Explo
            # asked for go now, one by one; loose non-audio goes too.
            for rel in from_explo:
                batches.append(("single", folder, [rel]))
            if folder == "":
                for rel in settled:
                    if rel not in from_explo:
                        batches.append(("single" if is_audio(rel) else "other", folder, [rel]))
            continue
        if not audio:
            batches.append(("other", folder, settled))
        elif len(audio) == 1 or len(from_explo) == len(audio):
            batches.append(("single", folder, settled))
        else:
            batches.append(("album", folder, settled))
    return batches


def free_path(path):
    path = pathlib.Path(path)
    if not path.exists():
        return path
    n = 2
    while (candidate := path.with_name(f"{path.stem} ({n}){path.suffix}")).exists():
        n += 1
    return candidate


def summary(report):
    parts = [f"{report['imported']} filed"]
    for key in ("replaced", "unmatched", "skipped", "corrupt", "other"):
        if report[key]:
            parts.append(f"{report[key]} {key}")
    return ", ".join(parts)


# -- the host side -----------------------------------------------------------

def env(name, default=None):
    value = os.environ.get(name, default)
    if value is None:
        sys.exit(f"music-ingest: {name} isn't set")
    return value


def credential(name):
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    path = pathlib.Path(directory, name) if directory else None
    return path.read_text().strip() if path and path.exists() else None


def request(url, method="GET", headers=None, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def kuma(status, message):
    url = credential("kuma-push-url")
    if not url:
        return
    push = url.split("?")[0]
    try:
        request(f"{push}?{urllib.parse.urlencode({'status': status, 'msg': message[:200]})}")
    except (urllib.error.URLError, OSError) as err:
        print(f"music-ingest: Kuma push to {urllib.parse.urlsplit(push).netloc} failed: {err}", file=sys.stderr)


def guard(library):
    """Refuse to run unless library is the NAS and really mounted."""
    kind = fstype_of(library, pathlib.Path("/proc/mounts").read_text())
    if not kind or not kind.startswith("nfs"):
        raise RuntimeError(f"{library} isn't an NFS mount (got {kind}); not touching anything")
    if not pathlib.Path(library, SENTINEL).exists():
        raise RuntimeError(f"{library}/{SENTINEL} is missing; is the NAS mounted?")


def lock(state):
    path = pathlib.Path(state, "beets", "lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "w")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def groups_in(downloads):
    groups = {}
    root = pathlib.Path(downloads)
    for entry in sorted(root.iterdir()) if root.exists() else []:
        if entry.is_file():
            groups.setdefault("", []).append((entry.name, entry.stat().st_mtime))
        elif entry.is_dir():
            files = [(str(p.relative_to(entry)), p.stat().st_mtime) for p in entry.rglob("*") if p.is_file()]
            if files:
                groups[entry.name] = files
    return groups


def sound(path):
    """Whether an audio file decodes."""
    if path.suffix.lower() == ".flac":
        check = ["flac", "-t", "-s", str(path)]
    else:
        check = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)]
    result = subprocess.run(check, capture_output=True, text=True)
    return result.returncode == 0 and (path.suffix.lower() == ".flac" or result.stdout.strip() not in ("", "N/A"))


def copy_plain(src, dest):
    """Copy a file's contents and times, not its permissions.

    shutil's default copy2 also copies the mode, and on the NAS's dataset,
    which has an NFSv4 ACL, any chmod is refused, so the move would fail
    halfway. New files there take their permissions from the ACL.
    """
    shutil.copyfile(src, dest)
    try:
        st = os.stat(src)
        os.utime(dest, ns=(st.st_atime_ns, st.st_mtime_ns))
    except OSError:
        pass
    return dest


def move(src, dest):
    dest = free_path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest), copy_function=copy_plain)
    return dest


def tail(path, offset):
    path = pathlib.Path(path)
    if not path.exists():
        return []
    with open(path, encoding="utf-8", errors="replace") as handle:
        handle.seek(offset)
        return handle.read().splitlines()


def size(path):
    path = pathlib.Path(path)
    return path.stat().st_size if path.exists() else 0


def prune_empty(root, now, settle_seconds):
    """Remove the empty folders under root, not root itself, that haven't
    changed for settle_seconds. Their times are read before any removal,
    since removing a folder changes its parent's, so a chain of empty
    folders goes in one pass."""
    root = pathlib.Path(root)
    folders = sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True)
    settled = set()
    for directory in folders:
        try:
            if now - directory.stat().st_mtime >= settle_seconds:
                settled.add(directory)
        except OSError:
            pass
    for directory in folders:
        try:
            if directory in settled and not any(directory.iterdir()):
                directory.rmdir()
        except OSError:
            pass


def prune_runs(runs, now, keep_seconds):
    """Remove the run folders whose report is older than keep_seconds and
    that hold no other file. A run that failed has no report and keeps its
    files in its folder for a person to look at, so its folder stays."""
    runs = pathlib.Path(runs)
    for folder in sorted(runs.iterdir()) if runs.exists() else []:
        report = folder / "report.json"
        try:
            if not report.is_file() or now - report.stat().st_mtime < keep_seconds:
                continue
            if any(p != report and not p.is_dir() for p in folder.rglob("*")):
                continue
            shutil.rmtree(folder)
        except OSError:
            pass


def navidrome_scan():
    login = credential("navidrome-login")
    if not login or ":" not in login:
        return
    user, password = login.split(":", 1)
    salt = secrets.token_hex(6)
    query = urllib.parse.urlencode({
        "u": user, "s": salt, "t": hashlib.md5((password + salt).encode()).hexdigest(),
        "v": "1.16.1", "c": "music-ingest", "f": "json",
    })
    try:
        request(f"{env('NAVIDROME_URL')}/rest/startScan.view?{query}")
    except (urllib.error.URLError, OSError) as err:
        print(f"music-ingest: Navidrome scan request failed: {err}", file=sys.stderr)


def run():
    downloads, state, library, media = env("DOWNLOADS"), env("STATE"), env("LIBRARY"), env("MEDIA")
    beet, config = env("BEET"), env("BEETS_CONFIG")
    settle = int(env("SETTLE_MINUTES", "15")) * 60
    guard(library)
    held = lock(state)

    now = time.time()
    prune_empty(pathlib.Path(media, REVIEW), now, settle)
    prune_runs(pathlib.Path(state, "runs"), now, KEEP_RUNS_DAYS * 86400)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    journal = subprocess.run(
        ["journalctl", "-u", env("EXPLO_UNIT"), "--since", "-14 days", "-o", "cat", "--no-pager"],
        capture_output=True, text=True,
    ).stdout
    explo = explo_names(journal)
    batches = plan(groups_in(downloads), now, settle, explo)

    report = {"run": stamp, "imported": 0, "replaced": 0, "unmatched": 0, "skipped": 0, "corrupt": 0, "other": 0,
              "from_explo": 0, "files": {"unmatched": [], "skipped": [], "corrupt": [], "other": []}}
    if not batches:
        prune_empty(downloads, now, settle)
        kuma("up", "nothing to file")
        return report

    work = pathlib.Path(state, "runs", stamp)
    review = pathlib.Path(media, REVIEW)
    taken_audio = 0
    explo_taken = set()
    for kind, folder, files in batches:
        for rel in files:
            src = pathlib.Path(downloads, folder, rel)
            if kind == "other":
                dest = move(src, pathlib.Path(media, "Unsorted", folder, rel))
                report["other"] += 1
                report["files"]["other"].append(str(dest))
                continue
            if not is_audio(rel):
                move(src, work / "extras" / folder / rel)
                continue
            if not sound(src):
                dest = move(src, review / "corrupt" / stamp / folder / rel)
                report["corrupt"] += 1
                report["files"]["corrupt"].append(str(dest))
                continue
            base = "singles" if kind == "single" else "albums"
            # Each album keeps its folder, which beets imports as one album;
            # `-s` makes every file under singles/ a task of its own.
            target = work / base / (folder or "loose") / rel
            move(src, target)
            taken_audio += 1
            if os.path.basename(rel) in explo:
                explo_taken.add(os.path.basename(rel))

    log_path = pathlib.Path(state, "beets", "import.log")
    decisions_path = pathlib.Path(state, "decisions.jsonl")
    log_offset, decisions_offset = size(log_path), size(decisions_path)
    for base, flags in (("albums", []), ("singles", ["-s"])):
        if (work / base).exists():
            result = subprocess.run([beet, "-c", config, "import", "-q", *flags, str(work / base)])
            if result.returncode != 0:
                raise RuntimeError(f"beet import of {work / base} exited {result.returncode}; its files are still in {work}")

    entries = parse_import_log(tail(log_path, log_offset))
    decisions = [json.loads(line) for line in tail(decisions_path, decisions_offset) if line.strip()]
    report["replaced"] = sum(1 for d in decisions if d.get("action") == "replaced")

    leftover_audio = 0
    for base in ("albums", "singles"):
        for path in sorted(p for p in (work / base).rglob("*") if p.is_file()) if (work / base).exists() else []:
            rel = path.relative_to(work / base)
            if is_audio(path):
                reason = leftover_reason(str(path), entries, decisions)
                leftover_audio += 1
                if os.path.basename(path) in explo_taken:
                    explo_taken.discard(os.path.basename(path))
            else:
                reason = "extras"
            dest = move(path, review / reason / stamp / rel)
            if reason in ("unmatched", "skipped"):
                report[reason] += 1
                report["files"][reason].append(str(dest))
    extras = work / "extras"
    for path in sorted(p for p in extras.rglob("*") if p.is_file()) if extras.exists() else []:
        move(path, review / "extras" / stamp / path.relative_to(extras))

    report["imported"] = taken_audio - leftover_audio
    report["from_explo"] = len(explo_taken)
    prune_empty(downloads, now, settle)
    prune_empty(work, time.time(), 0)
    work.mkdir(parents=True, exist_ok=True)
    (work / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))

    if report["imported"]:
        navidrome_scan()
    if report["from_explo"]:
        pathlib.Path(state, "explo-rebuild.request").touch()
    held.close()
    print(f"music-ingest: {summary(report)}")
    kuma("up", summary(report))
    return report


def index():
    state, library = env("STATE"), env("LIBRARY")
    guard(library)
    held = lock(state)
    marker = pathlib.Path(state, "indexed")
    if marker.exists():
        print("music-ingest: the library is already indexed")
        return
    result = subprocess.run([env("BEET"), "-c", env("BEETS_INDEX_CONFIG"), "import", "-q", "-A", "-W", "-C", library])
    if result.returncode != 0:
        raise SystemExit(f"music-ingest: indexing {library} failed ({result.returncode})")
    marker.write_text(datetime.datetime.now().isoformat())
    held.close()


def digest():
    review = pathlib.Path(env("MEDIA"), REVIEW)
    counts = {}
    for name in ("unmatched", "skipped", "corrupt", "replaced"):
        folder = review / name
        counts[name] = sum(1 for p in folder.rglob("*") if p.is_file() and is_audio(p)) if folder.exists() else 0
    waiting = counts["unmatched"] + counts["skipped"] + counts["corrupt"]
    text = (f"{counts['unmatched']} unmatched, {counts['skipped']} skipped and {counts['corrupt']} corrupt "
            f"songs wait in Media/{REVIEW}; {counts['replaced']} replaced copies are kept there too.")
    print(f"music-ingest: {text}")
    key = credential("alerta-key")
    if not key:
        return
    alert = {
        "environment": "Homelab",
        "resource": "music/review",
        "event": "MusicReviewWaiting",
        "severity": "warning" if waiting else "normal",
        "service": ["Music"],
        "group": "Music",
        "origin": "music-ingest",
        "tags": ["music-ingest"],
        "text": text,
        "attributes": {"notificationTitle": f"Music: {waiting} songs to review" if waiting else "Music: nothing to review"},
    }
    request(f"{env('ALERTA_URL')}/alert", "POST", {"Authorization": f"Key {key}", "Accept": "application/json"}, alert)


def main(argv):
    mode = argv[1] if len(argv) > 1 else "run"
    action = {"run": run, "index": index, "digest": digest}.get(mode)
    if action is None:
        sys.exit(f"usage: {argv[0]} [run|index|digest]")
    try:
        action()
    except Exception as err:
        if mode == "run":
            kuma("down", f"music-ingest failed: {err}")
        raise


if __name__ == "__main__":
    main(sys.argv)
