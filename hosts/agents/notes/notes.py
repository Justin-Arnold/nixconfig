#!/usr/bin/env python3
"""notes: the vault service on the agents host.

Justin's second brain is one Obsidian vault on Obsidian Sync. notes-sync
(Obsidian's headless client) keeps this host's copy at VAULT, and this
service owns that copy for the Hermes agents. They reach it only through
their notes MCP server (modules/roles/hermes-agents/notes-mcp), which sends
one JSON request per connection to this service's Unix socket.

Who's calling comes from the kernel (SO_PEERCRED): the socket hands over the
caller's uid, and NOTES_AGENTS maps the agents' uids to their names. Any
other uid is refused, and the agents hold no credential for any of this.

The vault is also a git repository, kept only on this host (Obsidian skips
dot-folders, so .git never syncs). Every change an agent makes is one
commit under its name; every change that arrives through Sync, from Justin's
devices, is committed as "Obsidian Sync" before an agent's request runs and
every WATCH_SECONDS. That history is what note_history reads, what an undo
restores from, and what notes-scan.py checks for secrets.

What it refuses:
- paths outside the vault, through a symlink, in a dot-folder, or not
  ending in .md, and a new path that differs from an existing one only in
  case (Justin's Macs would treat them as one);
- text an agent adds that looks like a secret or private data (the Jev
  server's patterns, loaded from NOTES_PATTERNS, plus the ones below). Reads
  show such text as a redaction marker, and a write that carries the marker
  back is refused, so a rewrite can't destroy what was hidden;
- a rewrite of a note that changed since the agent read it;
- more than WRITES_PER_HOUR writes an hour per agent, and notes over
  MAX_NOTE_BYTES.

Every file is written to a dot-named temporary file and renamed into place,
so Sync never uploads half a note.

Justin's lists (shopping, gift ideas) are notes too, changed only through
the list operations; see "Lists" below. NOTES_LIST_CALLERS names the callers
that may use those and nothing else: the lists gateway, Home Assistant's way
in.

Environment: VAULT, STATE_DIR (status.json), NOTES_AGENTS (uid=name,...),
NOTES_LIST_CALLERS (uid=name,...), NOTES_PATTERNS (the Jev server),
WATCH_SECONDS (10), WRITES_PER_HOUR (120), MAX_NOTE_BYTES (262144),
NOTES_LISTS_DIR (02. Areas/Lists), NOTES_LIST_ARCHIVE (07. Archive/Lists),
LIST_SWEEP_MINUTES (10), and NOTES_LISTEN, a socket path to bind, only when systemd doesn't pass a socket
(LISTEN_FDS).
"""
import collections
import datetime
import difflib
import importlib.util
import json
import os
import pathlib
import posixpath
import re
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.parse

VAULT = pathlib.Path(os.environ.get("VAULT", "/var/lib/notes/vault"))
STATE_DIR = pathlib.Path(os.environ.get("STATE_DIR", "/var/lib/notes"))
WATCH_SECONDS = float(os.environ.get("WATCH_SECONDS", "10"))
WRITES_PER_HOUR = int(os.environ.get("WRITES_PER_HOUR", "120"))
MAX_NOTE_BYTES = int(os.environ.get("MAX_NOTE_BYTES", "262144"))

MAX_REQUEST = 1_100_000
MAX_INSERT = 65_536
MAX_MESSAGE = 200
MAX_PATH_BYTES = 512
MAX_PART_BYTES = 200
MAX_READ_BYTES = 8_000_000
MAX_INDEX_BYTES = 1_000_000
MAX_LINK_UPDATES = 200
DEADLINE = 50

SYNC_AUTHOR = ("Obsidian Sync", "sync@notes.invalid")
COMMITTER = ("notes service", "notes@agents.invalid")
MARKER = "⟦redacted"
BAD_CHARS = set('*"<>:|?#^[]\\')


class Refused(Exception):
    """A request this service won't carry out, with the reason the agent sees."""


# Secrets and private data ------------------------------------------------

def _load_patterns():
    path = os.environ.get("NOTES_PATTERNS")
    if not path:
        return []
    spec = importlib.util.spec_from_file_location("jev_server", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The generic "password: value" rule is replaced by GENERIC below, which
    # lets placeholders through.
    return [(rx, kind, re.sub(r"[^a-z0-9]+", "-", kind.lower().removeprefix("a ").removeprefix("an ")).strip("-"))
            for rx, kind in module.SECRET_PATTERNS if "credential" not in kind]


EXTRA_PATTERNS = [
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "a JSON web token", "jwt"),
    (re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{33}\b"), "a Telegram bot token", "telegram-token"),
    (re.compile(r"\b[MN][A-Za-z\d]{23,25}\.[\w-]{6}\.[\w-]{27,38}\b"), "a Discord bot token", "discord-token"),
    (re.compile(r"\bdp\.(?:st|pt|sa|ct|scim|audit)\.[A-Za-z0-9_.-]{20,}"), "a Doppler token", "doppler-token"),
    (re.compile(r"\btskey-[A-Za-z0-9-]{20,}"), "a Tailscale key", "tailscale-key"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "a Google API key", "google-key"),
    (re.compile(r"\b[rs]k_live_[0-9A-Za-z]{20,}"), "a Stripe key", "stripe-key"),
    (re.compile(r"\bhf_[A-Za-z0-9]{30,}"), "a Hugging Face token", "huggingface-token"),
    (re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"), "an npm token", "npm-token"),
    (re.compile(r"PVEAPIToken=\S+"), "a Proxmox API token", "proxmox-token"),
    (re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b"), "a social security number", "ssn"),
]
GENERIC = re.compile(r"(?i)\b(?:password|passwd|passphrase|secret|token|api[_-]?key)\s*[:=]\s*(\S{8,})")
# A value that only says where a secret is, or stands in for one.
PLACEHOLDER = re.compile(r"""[`'"]?(?:<[^>]*>|\$\{[^}]*\}|\.{3,}|\*{3,}|[a-z0-9][a-z0-9._-]*(?:/[a-z0-9._-]+)+)[`'"]?[.,;:)]*""")
CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}\b")
PRIVATE_KINDS = {"ssn", "card", "iban"}
PATTERNS = _load_patterns() + EXTRA_PATTERNS


def _luhn(digits):
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _card(digits):
    if not 13 <= len(digits) <= 19 or not _luhn(digits):
        return False
    two, four = int(digits[:2]), int(digits[:4])
    return (digits[0] == "4" or 51 <= two <= 55 or 2221 <= four <= 2720 or two in (34, 37, 65)
            or four == 6011 or 644 <= int(digits[:3]) <= 649)


def _iban(value):
    s = value.replace(" ", "")
    if not 15 <= len(s) <= 34:
        return False
    moved = s[4:] + s[:4]
    try:
        return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1
    except ValueError:
        return False


def secret_hits(text):
    """(start, end, description, slug) for everything in text that looks like a secret or private data."""
    hits = []
    for rx, kind, slug in PATTERNS:
        hits += [(m.start(), m.end(), kind, slug) for m in rx.finditer(text)]
    for m in GENERIC.finditer(text):
        if not PLACEHOLDER.fullmatch(m.group(1)):
            hits.append((m.start(1), m.end(1), "something that looks like a credential", "credential"))
    for m in CARD.finditer(text):
        if _card(re.sub(r"\D", "", m.group())):
            hits.append((m.start(), m.end(), "a card number", "card"))
    for m in IBAN.finditer(text):
        if _iban(m.group()):
            hits.append((m.start(), m.end(), "a bank account number (IBAN)", "iban"))
    return sorted(hits)


def refuse_secrets(text, where):
    hits = secret_hits(text)
    if hits:
        raise Refused(f"{where} looks like it holds {hits[0][2]}, which never goes in the vault; write where it "
                      "lives instead (its SOPS secret's name, or \"in 1Password\")")
    if MARKER in text:
        raise Refused(f"{where} has a redaction marker in it: leave the redacted part of the note as it is, and "
                      "change the rest with replace_in_note")


def redact(text):
    """text with every secret-shaped part replaced by a marker, and whether anything was."""
    out, last = [], 0
    for start, end, kind, _ in secret_hits(text):
        if start < last:
            continue
        out += [text[last:start], f"{MARKER}: {kind}⟧"]
        last = end
    out.append(text[last:])
    return "".join(out), last > 0


# Git ----------------------------------------------------------------------

GIT_OPTS = ["-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", "-c", "core.fsmonitor=false",
            "-c", "commit.gpgsign=false", "-c", "core.quotepath=off", "-c", "core.autocrlf=false",
            "-c", "protocol.allow=never", "-c", "safe.directory=*"]


def git(*args, check=True, env=None, raw=False):
    full_env = {"PATH": os.environ.get("PATH", ""), "HOME": str(STATE_DIR), "LC_ALL": "C.UTF-8",
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
                "GIT_OPTIONAL_LOCKS": "0"}
    full_env.update(env or {})
    proc = subprocess.run(["git", *GIT_OPTS, "-C", str(VAULT), *args], capture_output=True, env=full_env,
                          timeout=DEADLINE)
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {proc.stderr.decode(errors='replace').strip()[:300]}")
    return proc if raw else proc.stdout.decode("utf-8", "replace")


def init_repo():
    VAULT.mkdir(parents=True, exist_ok=True)
    if not (VAULT / ".git").is_dir():
        git("init", "-q", "-b", "main")
    # Dot-files are Obsidian's config, its trash and this service's
    # temporary files; Sync skips them too.
    (VAULT / ".git" / "info").mkdir(exist_ok=True)
    (VAULT / ".git" / "info" / "exclude").write_text(".*\n")


def has_head():
    return git("rev-parse", "-q", "--verify", "HEAD", check=False, raw=True).returncode == 0


def commit(paths, author, message, trailers=""):
    """Commits the given paths (and only them) under author; the new commit's id, or None if nothing changed."""
    git("add", "-A", "--", *paths)
    if git("diff", "--cached", "--quiet", check=False, raw=True).returncode == 0:
        return None
    env = {"GIT_AUTHOR_NAME": author[0], "GIT_AUTHOR_EMAIL": author[1],
           "GIT_COMMITTER_NAME": COMMITTER[0], "GIT_COMMITTER_EMAIL": COMMITTER[1]}
    args = ["commit", "-q", "--no-verify", "-m", message] + (["-m", trailers] if trailers else [])
    git(*args, env=env)
    return git("rev-parse", "HEAD").strip()


def settle():
    """Commits whatever changed outside this service (that is, through Sync) as Obsidian Sync."""
    status = git("status", "--porcelain", "-z", "--untracked-files=all")
    if not status:
        return None
    changed = sorted({entry[3:] for entry in status.split("\0") if len(entry) > 3})
    listed = ", ".join(changed[:10]) + (f" and {len(changed) - 10} more" if len(changed) > 10 else "")
    return commit(["."], SYNC_AUTHOR, f"Obsidian Sync: {len(changed)} file(s)", f"Files: {listed}")


def listing():
    """path -> blob id for every committed Markdown note."""
    out = {}
    for entry in git("ls-files", "-s", "-z").split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        mode, blob, _ = meta.split(" ")
        if mode in ("100644", "100755") and path.endswith(".md") and not any(p.startswith(".") for p in path.split("/")):
            out[path] = blob
    return out


# Paths ----------------------------------------------------------------------

def clean_path(p, note=True):
    """A vault-relative path, checked; Refused otherwise."""
    if not isinstance(p, str) or (note and not p.strip()):
        raise Refused("path is a note's path in the vault, like `00. Inbox/idea.md`")
    p = unicodedata.normalize("NFC", p.strip().strip("/") if not note else p.strip())
    if not p and not note:
        return ""
    if len(p.encode()) > MAX_PATH_BYTES:
        raise Refused("that path is too long")
    if p.startswith("/") or any(ord(c) < 32 or ord(c) == 127 for c in p) or BAD_CHARS & set(p):
        raise Refused(f"{p!r} isn't a path this vault takes: no leading /, no control characters and none of "
                      "* \" < > : | ? # ^ [ ] \\")
    for part in p.split("/"):
        if not part or part in (".", "..") or part.startswith(".") or part.endswith((" ", ".")) \
                or len(part.encode()) > MAX_PART_BYTES:
            raise Refused(f"{p!r} isn't a path this vault takes: no empty, . or .. parts, nothing starting with "
                          "a dot, and nothing ending in a space or a dot")
    if note and not p.endswith(".md"):
        raise Refused(f"{p!r} isn't a note: notes end in .md")
    full = VAULT
    for part in p.split("/"):
        full = full / part
        try:
            info = os.lstat(full)
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode):
            raise Refused(f"{p!r} goes through a symbolic link, which this service doesn't follow")
    if not os.path.realpath(VAULT / p).startswith(os.path.realpath(VAULT) + os.sep):
        raise Refused(f"{p!r} is outside the vault")
    return p


def check_new_path(p, notes):
    if p in notes or (VAULT / p).exists():
        raise Refused(f"{p} already exists")
    lower = {q.lower(): q for q in notes}
    if p.lower() in lower:
        raise Refused(f"{lower[p.lower()]} already exists, differing only in case; Justin's Macs would see one note")
    folders = {}
    for q in notes:
        parts = q.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            folder = "/".join(parts[:i])
            folders.setdefault(folder.lower(), folder)
    parts = p.split("/")[:-1]
    for i in range(1, len(parts) + 1):
        folder = "/".join(parts[:i])
        if folders.get(folder.lower(), folder) != folder:
            raise Refused(f"use the existing folder {folders[folder.lower()]}/ (it differs from {folder}/ only in case)")


def read_text(p):
    full = VAULT / p
    info = os.lstat(full)
    if not stat.S_ISREG(info.st_mode):
        raise Refused(f"{p} isn't a note")
    if info.st_size > MAX_READ_BYTES:
        raise Refused(f"{p} is {info.st_size:,} bytes, too big to read")
    return full.read_bytes().decode("utf-8", "replace")


def write_text(p, text):
    data = text.encode("utf-8")
    if len(data) > MAX_NOTE_BYTES:
        raise Refused(f"a note can be at most {MAX_NOTE_BYTES:,} bytes; this would be {len(data):,}")
    full = VAULT / p
    full.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix=".notes-", suffix=".tmp", dir=full.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, full)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# Parsing ----------------------------------------------------------------------

FENCE = re.compile(r"^\s*(```|~~~)")
HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
TAG = re.compile(r"(?<![\w&/#\[\]`])#([A-Za-z0-9_/-]*[A-Za-z_/-][A-Za-z0-9_/-]*)")
WIKILINK = re.compile(r"(!?)\[\[([^\[\]|#^\n]*)(#[^\[\]|\n]*)?(?:\|([^\[\]\n]*))?\]\]")
MDLINK = re.compile(r"(?<!!)\[([^\]\n]*)\]\(<?([^)<>\s]+?\.md)(#[^)\s>]*)?>?\)")
INLINE_CODE = re.compile(r"`[^`\n]*`")


def frontmatter(text):
    """(fields, body start line): the simple top-level fields of a YAML front matter block."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, 0
    for end in range(1, min(len(lines), 400)):
        if lines[end].strip() in ("---", "..."):
            break
    else:
        return {}, 0
    fields, key = {}, None
    for line in lines[1:end]:
        item = re.match(r"^\s+-\s+(.*)$", line)
        if item and key:
            if not isinstance(fields[key], list):
                fields[key] = [] if fields[key] == "" else [fields[key]]
            fields[key].append(item.group(1).strip().strip("'\""))
            continue
        pair = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if not pair:
            continue
        key, value = pair.group(1), pair.group(2).strip()
        if value.startswith("[") and value.endswith("]"):
            fields[key] = [v.strip().strip("'\"") for v in value[1:-1].split(",") if v.strip()]
        else:
            fields[key] = value.strip("'\"")
    return fields, end + 1


def as_list(value):
    if isinstance(value, list):
        return [str(v) for v in value if str(v).strip()]
    return [v for v in re.split(r"[,\s]+", str(value or "")) if v]


def parse(p, text):
    fields, body_start = frontmatter(text)
    tags = {t.lstrip("#") for t in as_list(fields.get("tags", fields.get("tag")))}
    raw = fields.get("aliases", fields.get("alias"))
    aliases = [str(a) for a in raw] if isinstance(raw, list) else [a.strip() for a in str(raw or "").split(",") if a.strip()]
    headings, links, fenced = [], [], False
    for n, line in enumerate(text.split("\n"), 1):
        if n <= body_start:
            continue
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        h = HEADING.match(line)
        if h:
            headings.append({"level": len(h.group(1)), "text": h.group(2), "line": n})
        plain = INLINE_CODE.sub("", line)
        if not h:
            tags |= set(TAG.findall(plain))
        for m in WIKILINK.finditer(plain):
            links.append({"target": m.group(2).strip() or None, "heading": (m.group(3) or "")[1:] or None,
                          "embed": bool(m.group(1)), "line": n, "text": line.strip(), "kind": "wiki"})
        for m in MDLINK.finditer(plain):
            target = urllib.parse.unquote(m.group(2))
            if "://" in target:
                continue
            links.append({"target": target, "heading": (m.group(3) or "")[1:] or None, "embed": False,
                          "line": n, "text": line.strip(), "kind": "md"})
    return {"title": posixpath.basename(p)[:-3], "fields": fields, "tags": sorted(tags, key=str.lower),
            "aliases": aliases, "headings": headings, "links": links}


class Index:
    """Parsed notes, by blob id, so a note is parsed once per version."""

    def __init__(self):
        self.by_blob = {}
        self.notes = {}

    def refresh(self):
        self.notes = listing()
        live = set(self.notes.values())
        self.by_blob = {b: m for b, m in self.by_blob.items() if b in live}
        return self.notes

    def meta(self, p):
        blob = self.notes[p]
        if blob not in self.by_blob:
            try:
                size = os.lstat(VAULT / p).st_size
                text = read_text(p) if size <= MAX_INDEX_BYTES else ""
            except (OSError, Refused):
                text = ""
            meta = parse(p, text)
            meta["text"] = text
            meta["lower"] = text.lower()
            self.by_blob[blob] = meta
        return self.by_blob[blob]

    def resolve(self, target, from_path=None, kind="wiki"):
        """The note a link points at, as Obsidian would find it, or None."""
        if not target:
            return from_path
        t = target.strip()
        if kind == "md" and from_path:
            t = posixpath.normpath(posixpath.join(posixpath.dirname(from_path), t))
        if not t.lower().endswith(".md"):
            t += ".md"
        if t in self.notes:
            return t
        tl = t.lower()
        matches = [q for q in self.notes if q.lower() == tl or q.lower().endswith("/" + tl)]
        if not matches:
            return None
        here = posixpath.dirname(from_path or "")
        return sorted(matches, key=lambda q: (posixpath.dirname(q) != here, q.count("/"), q))[0]

    def find(self, path_or_link):
        if isinstance(path_or_link, str) and path_or_link.strip().endswith(".md"):
            p = clean_path(path_or_link)
            if p in self.notes:
                return p
        target = str(path_or_link or "").strip()
        if target.startswith("[[") and target.endswith("]]"):
            target = target[2:-2]
        target = target.split("|")[0].split("#")[0]
        found = self.resolve(target) if target else None
        if not found:
            raise Refused(f"there's no note at {path_or_link!r}; search_notes or list_notes finds one")
        return found


INDEX = Index()


# Requests ----------------------------------------------------------------------

def text_arg(value, name, limit, empty=False):
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise Refused(f"{name} is text" + ("" if empty else ", and can't be empty"))
    if len(value.encode()) > limit:
        raise Refused(f"{name} can be at most {limit:,} bytes")
    return value


def int_arg(value, name, low, high):
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise Refused(f"{name} is a whole number from {low:,} to {high:,}")
    return value


def message_arg(value):
    value = text_arg(value, "message", 1000)
    value = " ".join(value.split())
    if len(value) > MAX_MESSAGE:
        raise Refused(f"message is one line of at most {MAX_MESSAGE} characters: what changed and why")
    refuse_secrets(value, "message")
    return value


def iso_mtime(p):
    try:
        return datetime.datetime.fromtimestamp(os.lstat(VAULT / p).st_mtime, datetime.timezone.utc) \
            .strftime("%Y-%m-%dT%H:%M:%SZ")
    except OSError:
        return None


def last_change(p, rev="HEAD"):
    if not has_head():
        return None
    out = git("log", "-1", "--format=%H%x1f%an%x1f%aI", rev, "--", p).strip()
    if not out:
        return None
    commit_id, author, date = out.split("\x1f")
    return {"commit": commit_id, "author": author, "date": date}


def snippet(line):
    text, _ = redact(line.strip())
    return text[:200]


def search_notes(agent, query="", tag="", folder="", limit=10):
    query = text_arg(query, "query", 500, empty=True)
    tag = text_arg(tag, "tag", 200, empty=True).lstrip("#").lower()
    folder = clean_path(folder, note=False) if folder else ""
    limit = int_arg(limit, "limit", 1, 50)
    terms = [(a or b).lower() for a, b in re.findall(r'"([^"]+)"|(\S+)', query)]
    if not terms and not tag:
        raise Refused("give a query, a tag, or both")
    found = []
    for p in INDEX.notes:
        if folder and not p.startswith(folder + "/"):
            continue
        m = INDEX.meta(p)
        tags = [t.lower() for t in m["tags"]]
        if tag and not any(t == tag or t.startswith(tag + "/") for t in tags):
            continue
        title, aliases = m["title"].lower(), " ".join(m["aliases"]).lower()
        heads = " ".join(h["text"] for h in m["headings"]).lower()
        path_l = p.lower()
        score = 0
        for term in terms:
            body = m["lower"].count(term)
            if not (body or term in title or term in aliases or term in path_l or term in " ".join(tags)):
                break
            score += 10 * (term in title) + 6 * (term in aliases) + 4 * (term in heads) + 3 * (term in tags) \
                + 2 * (term in path_l) + min(body, 5)
        else:
            found.append((score, os.lstat(VAULT / p).st_mtime if (VAULT / p).exists() else 0, p, m))
    found.sort(key=lambda f: (-f[0], -f[1], f[2]))
    results = []
    for score, _, p, m in found[:limit]:
        snippets = []
        for n, line in enumerate(m["text"].split("\n"), 1):
            if terms and any(t in line.lower() for t in terms):
                snippets.append({"line": n, "text": snippet(line)})
                if len(snippets) == 3:
                    break
        results.append({"path": p, "title": m["title"], "tags": m["tags"], "score": score, "snippets": snippets})
    return {"results": results, "total": len(found), "truncated": len(found) > limit}


def read_note(agent, path="", start_line=1, max_chars=30_000, revision=""):
    start_line = int_arg(start_line, "start_line", 1, 10_000_000)
    max_chars = int_arg(max_chars, "max_chars", 1_000, 60_000)
    revision = text_arg(revision, "revision", 64, empty=True).strip()
    if revision:
        if not re.fullmatch(r"[0-9a-f]{7,40}", revision):
            raise Refused("revision is a commit id from note_history")
        p = clean_path(path) if str(path).endswith(".md") else INDEX.find(path)
        shown = git("show", f"{revision}:{p}", check=False, raw=True)
        if shown.returncode != 0:
            raise Refused(f"{p} didn't exist at {revision}")
        text = shown.stdout.decode("utf-8", "replace")
        blob = git("rev-parse", f"{revision}:{p}").strip()
        change = last_change(p, revision)
    else:
        p = INDEX.find(path)
        text, blob, change = read_text(p), INDEX.notes[p], last_change(p)
    meta = parse(p, text)
    lines = text.split("\n")
    out, size, end = [], 0, start_line - 1
    for line in lines[start_line - 1:]:
        if size + len(line) + 1 > max_chars and out:
            break
        out.append(line[:max_chars])
        size += len(line) + 1
        end += 1
    content, hidden = redact("\n".join(out))
    fields = {k: (redact(v)[0] if isinstance(v, str) else [redact(x)[0] for x in v]) for k, v in meta["fields"].items()}
    links = []
    for link in meta["links"][:200]:
        links.append({"target": link["target"], "heading": link["heading"],
                      "path": INDEX.resolve(link["target"], p, link["kind"])})
    return {"path": p, "title": meta["title"], "revision": blob, "last_change": change, "frontmatter": fields,
            "tags": meta["tags"], "aliases": meta["aliases"], "headings": meta["headings"], "links_out": links,
            "content": content, "start_line": start_line, "end_line": end, "total_lines": len(lines),
            "truncated": end < len(lines), "redacted": hidden}


def list_notes(agent, folder="", recursive=False, sort="name", limit=200):
    folder = clean_path(folder, note=False) if folder else ""
    if not isinstance(recursive, bool):
        raise Refused("recursive is true or false")
    if sort not in ("name", "recent"):
        raise Refused('sort is "name" or "recent"')
    limit = int_arg(limit, "limit", 1, 500)
    prefix = folder + "/" if folder else ""
    notes, folders = [], set()
    for p in INDEX.notes:
        if not p.startswith(prefix):
            continue
        rest = p[len(prefix):]
        if "/" in rest and not recursive:
            folders.add(prefix + rest.split("/")[0])
            continue
        try:
            size = os.lstat(VAULT / p).st_size
        except OSError:
            size = None
        notes.append({"path": p, "title": posixpath.basename(p)[:-3], "bytes": size, "changed": iso_mtime(p)})
    if folder and not notes and not folders:
        raise Refused(f"there's no folder {folder}/ with notes in it")
    notes.sort(key=(lambda n: n["path"].lower()) if sort == "name" else (lambda n: n["changed"] or ""),
               reverse=sort == "recent")
    return {"folder": folder, "folders": sorted(folders, key=str.lower), "notes": notes[:limit],
            "total": len(notes), "truncated": len(notes) > limit}


def backlinks(agent, path=""):
    p = INDEX.find(path)
    out = []
    for q in sorted(INDEX.notes):
        if q == p:
            continue
        m = INDEX.meta(q)
        for link in m["links"]:
            if link["target"] and INDEX.resolve(link["target"], q, link["kind"]) == p:
                out.append({"path": q, "title": m["title"], "line": link["line"], "text": snippet(link["text"])})
                if len(out) >= 200:
                    return {"path": p, "backlinks": out, "truncated": True}
    return {"path": p, "backlinks": out, "truncated": False}


def note_history(agent, path="", limit=10):
    p = clean_path(path) if str(path).strip().endswith(".md") else INDEX.find(path)
    limit = int_arg(limit, "limit", 1, 50)
    if not has_head():
        return {"path": p, "history": []}
    out = git("log", "--follow", f"-n{limit}", "--name-status", "--format=%x1e%H%x1f%an%x1f%aI%x1f%s", "--", p)
    history = []
    for chunk in out.split("\x1e")[1:]:
        lines = [line for line in chunk.split("\n") if line]
        commit_id, author, date, subject = lines[0].split("\x1f", 3)
        change, at = "modified", p
        for line in lines[1:]:
            parts = line.split("\t")
            at = parts[-1]
            if parts[0].startswith("A"):
                change = "added"
            elif parts[0].startswith("D"):
                change = "deleted"
            elif parts[0].startswith("R") and len(parts) == 3:
                change = f"moved from {parts[1]}"
        # path is where the note was at that commit, which read_note needs with the commit as its revision.
        history.append({"commit": commit_id, "path": at, "author": author, "date": date, "message": subject,
                        "change": change})
    return {"path": p, "history": history}


# Writes ------------------------------------------------------------------------

WRITES = collections.defaultdict(collections.deque)


def count_write(agent):
    now = time.monotonic()
    times = WRITES[agent]
    while times and now - times[0] > 3600:
        times.popleft()
    if len(times) >= WRITES_PER_HOUR:
        raise Refused(f"{agent} has made {WRITES_PER_HOUR} changes to the vault in the last hour, the most it may; "
                      "try again later")
    times.append(now)


def author_of(agent):
    return (f"{agent.capitalize()} (agent)", f"hermes-{agent}@agents.invalid")


def save(agent, tool, paths, message):
    commit_id = commit(paths, author_of(agent), message, f"Agent: {agent}\nTool: {tool}")
    INDEX.refresh()
    return commit_id


def written(p, commit_id):
    return {"path": p, "revision": INDEX.notes.get(p), "commit": commit_id}


def create_note(agent, path="", content="", message=""):
    p = clean_path(path)
    content = text_arg(content, "content", MAX_NOTE_BYTES, empty=True)
    message = message_arg(message)
    not_a_list(p)
    check_new_path(p, INDEX.notes)
    refuse_secrets(p, "path")
    refuse_secrets(content, "content")
    count_write(agent)
    write_text(p, content if content.endswith("\n") or not content else content + "\n")
    return written(p, save(agent, "create_note", [p], message))


def section_end(lines, heading):
    """The index after the end of the section under heading (a heading's text, with or without #s)."""
    want = heading.strip().lstrip("#").strip().lower()
    fenced, start, level = False, None, None
    for i, line in enumerate(lines):
        if FENCE.match(line):
            fenced = not fenced
            continue
        h = None if fenced else HEADING.match(line)
        if not h:
            continue
        if start is None and h.group(2).strip().lower() == want:
            start, level = i, len(h.group(1))
        elif start is not None and len(h.group(1)) <= level:
            return i
    if start is None:
        return None
    return len(lines)


def append_to_note(agent, path="", text="", message="", heading="", create=False):
    text = text_arg(text, "text", MAX_INSERT)
    message = message_arg(message)
    heading = text_arg(heading, "heading", 300, empty=True)
    if not isinstance(create, bool):
        raise Refused("create is true or false")
    refuse_secrets(text, "text")
    addition = text.strip("\n")
    try:
        p = INDEX.find(path)
    except Refused:
        if not create:
            raise
        p = clean_path(path)
        not_a_list(p)
        check_new_path(p, INDEX.notes)
        refuse_secrets(p, "path")
        count_write(agent)
        body = (f"## {heading.strip().lstrip('#').strip()}\n\n" if heading.strip() else "") + addition + "\n"
        write_text(p, body)
        return written(p, save(agent, "append_to_note", [p], message))
    not_a_list(p)
    current = read_text(p)
    if heading.strip():
        lines = current.split("\n")
        end = section_end(lines, heading)
        if end is None:
            names = ", ".join(h["text"] for h in parse(p, current)["headings"][:20]) or "none"
            raise Refused(f"{p} has no heading {heading!r} (its headings: {names})")
        before = lines[:end]
        while before and not before[-1].strip():
            before.pop()
        after = lines[end:]
        new = "\n".join(before + ["", addition] + ([""] + after if after else [""]))
    else:
        new = (current.rstrip("\n") + "\n\n" if current.strip() else "") + addition + "\n"
    count_write(agent)
    write_text(p, new)
    return written(p, save(agent, "append_to_note", [p], message))


def replace_in_note(agent, path="", old="", new="", message="", replace_all=False):
    p = INDEX.find(path)
    not_a_list(p)
    old = text_arg(old, "old", MAX_INSERT)
    new = text_arg(new, "new", MAX_INSERT, empty=True)
    message = message_arg(message)
    if not isinstance(replace_all, bool):
        raise Refused("replace_all is true or false")
    refuse_secrets(new, "new")
    current = read_text(p)
    count = current.count(old)
    if count == 0:
        raise Refused(f"{p} doesn't contain that text; old has to match exactly, whitespace included (read the note again)")
    if count > 1 and not replace_all:
        raise Refused(f"that text is in {p} {count} times; give more of it so it's unique, or set replace_all")
    count_write(agent)
    write_text(p, current.replace(old, new) if replace_all else current.replace(old, new, 1))
    return {**written(p, save(agent, "replace_in_note", [p], message)), "replaced": count if replace_all else 1}


def rewrite_note(agent, path="", content="", revision="", message=""):
    p = INDEX.find(path)
    not_a_list(p)
    content = text_arg(content, "content", MAX_NOTE_BYTES, empty=True)
    revision = text_arg(revision, "revision", 64)
    message = message_arg(message)
    if revision != INDEX.notes[p]:
        raise Refused(f"{p} changed since you read it (it's at revision {INDEX.notes[p]} now): read it again and "
                      "redo your change on what's there")
    old_lines = set(read_text(p).split("\n"))
    added = "\n".join(line for line in content.split("\n") if line not in old_lines)
    refuse_secrets(added, "content")
    if MARKER in content:
        refuse_secrets(content, "content")
    count_write(agent)
    write_text(p, content if content.endswith("\n") or not content else content + "\n")
    return written(p, save(agent, "rewrite_note", [p], message))


def link_target(p, notes):
    """How a wikilink names p: its title when that's unique, else its path without .md."""
    title = posixpath.basename(p)[:-3].lower()
    same = [q for q in notes if posixpath.basename(q)[:-3].lower() == title]
    return posixpath.basename(p)[:-3] if same == [p] else p[:-3]


def linkers_of(p):
    """The notes that link to p; Refused when there are more than a move updates."""
    linkers = [q for q in INDEX.notes if q != p and any(
        link["target"] and INDEX.resolve(link["target"], q, link["kind"]) == p for link in INDEX.meta(q)["links"])]
    if len(linkers) > MAX_LINK_UPDATES:
        raise Refused(f"{len(linkers)} notes link to {p}, more than the {MAX_LINK_UPDATES} a move updates; "
                      "move it with update_links false, or ask Justin")
    return linkers


def move_note(agent, path="", new_path="", message="", update_links=True):
    p = INDEX.find(path)
    target = clean_path(new_path)
    message = message_arg(message)
    if not isinstance(update_links, bool):
        raise Refused("update_links is true or false")
    check_new_path(target, INDEX.notes)
    refuse_secrets(target, "new_path")
    linkers = linkers_of(p) if update_links else []
    count_write(agent)
    updated = relink_move(p, target, linkers)
    commit_id = save(agent, "move_note", [p, target] + updated, message)
    return {**written(target, commit_id), "moved_from": p, "links_updated": updated}


def relink_move(p, target, linkers):
    """Moves note p to target and points the links in linkers at its new place: the notes it changed."""
    (VAULT / target).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.rename(VAULT / p, VAULT / target)
    after = {**{q: b for q, b in INDEX.notes.items() if q != p}, target: INDEX.notes[p]}
    wiki_name = link_target(target, after)
    updated = []
    for q in linkers:
        q_now = target if q == p else q
        text = read_text(q_now)

        def wiki(m, q=q):
            if not m.group(2).strip() or INDEX.resolve(m.group(2).strip(), q, "wiki") != p:
                return m.group(0)
            alias = f"|{m.group(4)}" if m.group(4) is not None else ""
            return f"{m.group(1)}[[{wiki_name}{m.group(3) or ''}{alias}]]"

        def md(m, q=q):
            raw = urllib.parse.unquote(m.group(2))
            if "://" in raw or INDEX.resolve(raw, q, "md") != p:
                return m.group(0)
            rel = posixpath.relpath(target, posixpath.dirname(q) or ".")
            rel = urllib.parse.quote(rel) if "%" in m.group(2) else rel
            return f"[{m.group(1)}]({rel}{m.group(3) or ''})"

        new = MDLINK.sub(md, WIKILINK.sub(wiki, text))
        if new != text:
            write_text(q_now, new)
            updated.append(q_now)
    return updated


# Lists -------------------------------------------------------------------------
#
# Justin's lists (shopping, gift ideas, ...) are notes in LISTS_DIR, one per
# list: `- [ ] item` lines, under `## Name` headings when a list has sections
# (a person each, for gift ideas). LISTS_HUB links them all. Every change to
# a list goes through these operations, from the agents and from Home
# Assistant (through the lists gateway, a caller that may use nothing else).
# They find a list by its title or an alias, check an item isn't on it
# already before adding it, and say what they did in one sentence (message),
# which Home Assistant speaks.
#
# They're forgiving, because a voice assistant's model calls them with
# whatever Justin said: starting a list that exists adds to it, and the list
# can be left out when the item says where it goes. When one can't tell what
# was meant (which list, which of two scarves, whether to drop a section that
# still has items), it's refused with a question for the model to ask him.
#
# Ticking an item off removes its line. A tick made in Obsidian arrives as
# `- [x]` and the watch sweeps it out once the note has been quiet for
# LIST_SWEEP_MINUTES, so lines don't vanish while Justin is still shopping.
# Each change is one commit with List: and Via: trailers, and Added:,
# Removed: (bought or done), Dropped: (not needed after all), Renamed: or
# Moved:: the history a later look at buying habits reads. A finished list
# moves to LIST_ARCHIVE, since nothing in the vault is deleted.

LISTS_DIR = os.environ.get("NOTES_LISTS_DIR", "02. Areas/Lists").strip().strip("/")
LISTS_HUB = f"{LISTS_DIR}/Lists.md"
LIST_ARCHIVE = os.environ.get("NOTES_LIST_ARCHIVE", "07. Archive/Lists").strip().strip("/")
LIST_SWEEP_MINUTES = float(os.environ.get("LIST_SWEEP_MINUTES", "10"))
LIST_OPS = ("lists", "read_list", "add_to_list", "tick_off_list", "create_list", "rename_on_list", "move_on_list",
            "archive_list", "find_recipe")
LIST_ONLY = set()  # callers that may use the list operations and nothing else (NOTES_LIST_CALLERS)
SWEEP_AUTHOR = ("Lists sweep", "sweep@lists.invalid")
MAX_ITEM = 200
MAX_ITEMS = 25
MAX_LIST_NAME = 60
LIST_ITEM = re.compile(r"^[-*+][ \t]+(?:\[([ xX])\][ \t]+)?(.*?)[ \t]*$")
# Words at the start that don't change what an item is ("some milk", "2 eggs").
FILLER = {"a", "an", "the", "some", "any", "my", "our", "more", "another", "extra", "few", "couple", "of", "dozen",
          "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"}
# The ones that are also left out of what's written ("a necklace" is written "Necklace").
SPOKEN_FILLER = {"a", "an", "the", "some", "my", "our"}
SMALL_WORDS = {"a", "an", "and", "at", "by", "for", "in", "of", "on", "or", "the", "to"}
# Words two list names can share without being about the same thing (Shopping and Hardware Shopping).
GENERIC_LIST_WORDS = {"list", "shopping", "shop", "idea", "thing", "stuff", "todo", "to", "do", "gift", "present",
                      "grocery", "groceries", "for", "and", "the", "my", "our", "new"}
LINK_LINE = re.compile(r"^[-*+][ \t]+(\[\[[^\[\]\n]+\]\])[ \t]*$")
# What a list's source: says when it was started through the gateway.
SOURCES = {"ha": "Justin, by voice"}


def stem(word):
    """A crude singular, the same for both forms of most plurals (berries and berry, glasses and glass)."""
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "i"
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    if len(word) > 3 and word.endswith("y"):
        word = word[:-1] + "i"
    return word


def spelling(word):
    """The same for spellings of one word, as they're heard or typed: chile, chili, chilli and chilies, brocolli
    and broccoli, fillet and filet. Pasta and paste stay apart, and so do beer and berries."""
    if not word.isalpha():
        return word
    if len(word) >= 5:
        word = re.sub(r"(.)\1+", r"\1", word)
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "i"
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us")):
        word = word[:-1]
    if len(word) > 3 and word[-1] in "iy":
        word = word[:-1] + "e"
    return word


def words(text):
    """(stem, word) pairs to compare by: case, accents, punctuation, plurals and leading filler don't count."""
    t = unicodedata.normalize("NFKD", str(text).casefold())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"['’]s\b", "", t)
    raw = re.findall(r"\d+(?:[.,]\d+)?%|[^\W_]+", t)
    while len(raw) > 1 and (raw[0] in FILLER or re.fullmatch(r"\d+(?:[.,]\d+)?|\d+x|x\d+", raw[0])):
        raw.pop(0)
    return [(stem(w), w) for w in raw]


def alike(a, b):
    """Whether two words, as (stem, word), are one: equal stems, another spelling of it, or a typo in a long one."""
    (sa, wa), (sb, wb) = a, b
    return sa == sb or spelling(wa) == spelling(wb) or (
        min(len(wa), len(wb)) >= 5 and difflib.SequenceMatcher(None, wa, wb).ratio() >= 0.85)


def same(a, b):
    """Whether two items (as words) are the same thing: the same words, in order."""
    return bool(a and b) and len(a) == len(b) and all(alike(x, y) for x, y in zip(a, b))


def overlaps(a, b):
    """Whether one item's words are all in the other's (milk and oat milk)."""
    def within(x, y):
        return all(any(alike(w, v) for v in y) for w in x)
    return bool(a and b) and (within(a, b) or within(b, a))


def name_words(name):
    w = words(name)
    return w[:-1] if len(w) > 1 and w[-1][0] == "list" else w


def spoken_join(things):
    things = list(things)
    if len(things) <= 1:
        return "".join(things)
    return ", ".join(things[:-1]) + " and " + things[-1]


def spoken_or(things):
    things = [*things]
    return things[0] if len(things) == 1 else ", ".join(things[:-1]) + " or " + things[-1]


def list_phrase(title):
    return f"the {title}" if title.lower().endswith("list") else f"the {title} list"


def sentence(text):
    return text[:1].upper() + text[1:]


def one_line(value, name, limit):
    text = " ".join(text_arg(value, name, 1000).split())
    text = re.sub(r"^(?:[-*+>#]+\s*|\[[ xX]\]\s*)+", "", text)
    w = text.split(" ")
    while len(w) > 1 and w[0].lower() in SPOKEN_FILLER:
        w.pop(0)
    text = " ".join(w).strip()
    if not text:
        raise Refused(f"{name} can't be empty")
    if len(text) > limit:
        raise Refused(f"{name} is at most {limit} characters")
    refuse_secrets(text, name)
    return text


def clean_item(value):
    text = one_line(value, "item", MAX_ITEM)
    first = text.split(" ")[0]
    return text[:1].upper() + text[1:] if first.islower() else text


def titled(text):
    """Capitalizes the words of a name said in lowercase ("aunt mary" is "Aunt Mary")."""
    out = []
    for n, w in enumerate(text.split(" ")):
        out.append(w[:1].upper() + w[1:] if w.islower() and (n == 0 or w not in SMALL_WORDS) else w)
    return " ".join(out)


def clean_section(value):
    return titled(one_line(value, "section", MAX_LIST_NAME))


def clean_list_name(value, name="name"):
    text = one_line(value, name, 300)
    text = "".join(c for c in text if c not in BAD_CHARS and c != ",").strip(" .")
    text = re.sub(r"\s+list$", "", text, flags=re.I).strip(" .")
    if not text:
        raise Refused(f"{name} can't be empty")
    if len(text) > MAX_LIST_NAME:
        raise Refused(f"{name} is at most {MAX_LIST_NAME} characters")
    text = titled(text)
    if text.lower() == posixpath.basename(LISTS_HUB)[:-3].lower():
        raise Refused(f"{text} is the name of the note that links the lists; pick another")
    return text


def in_lists(p):
    return p.startswith(LISTS_DIR + "/")


def not_a_list(p):
    if in_lists(p):
        raise Refused(f"{p} is in {LISTS_DIR}/, where notes change only through the list operations "
                      f"({', '.join(LIST_OPS)})")


def list_via(agent, via):
    """Who a change is for, for the Via: trailer: the gateway says which of its clients; an agent is itself."""
    via = text_arg(via, "via", 64, empty=True).strip()
    if agent not in LIST_ONLY:
        if via:
            raise Refused("via is set by the lists gateway; leave it out")
        return agent
    if not re.fullmatch(r"[a-z0-9-]{1,32}", via):
        raise Refused("via is the gateway client's name")
    return via


def list_author(agent):
    if agent in LIST_ONLY:
        return (agent.replace("-", " ").capitalize(), f"{agent}@lists.invalid")
    return author_of(agent)


def optional_message(message):
    return message_arg(message) if isinstance(message, str) and message.strip() else ""


def flag_arg(value, name):
    if not isinstance(value, bool):
        raise Refused(f"{name} is true or false")
    return value


def names_arg(value, name):
    """A list of names or items, one per entry; the empty ones left out."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise Refused(f"{name} is a list, one per entry")
    value = [x for x in value if x.strip()]
    if len(value) > MAX_ITEMS:
        raise Refused(f"that's more than {MAX_ITEMS} {name} at once")
    return value


def is_flat(meta):
    """Whether a list's frontmatter says sections: false, so "food for the dog" stays one item."""
    return str(meta["fields"].get("sections", "")).strip().lower() in ("false", "no", "off")


def shares_name(a, b):
    """Whether two list names share a word that says what they're for (Christmas Ideas and Christmas Shopping)."""
    generic = {stem(w) for w in GENERIC_LIST_WORDS}
    return bool(({s for s, _ in name_words(a)} & {s for s, _ in name_words(b)}) - generic)


def all_lists():
    """path -> meta for every list note."""
    return {p: INDEX.meta(p) for p in sorted(INDEX.notes)
            if posixpath.dirname(p) == LISTS_DIR and p != LISTS_HUB}


def find_list(name):
    raw = " ".join(text_arg(name, "list", 300).split())
    want = name_words(raw)
    lists = all_lists()
    names = {p: [m["title"], *m["aliases"]] for p, m in lists.items()}
    found = [p for p, ns in names.items() if any(same(want, name_words(n)) for n in ns)]
    if not found:
        found = [p for p, ns in names.items() if any(overlaps(want, name_words(n)) for n in ns)]
    if len(found) == 1:
        return found[0]
    titles = [lists[p]["title"] for p in (found or lists)]
    if found:
        raise Refused(f"Which list: {spoken_or(titles)}?")
    raise Refused(f"There's no {raw} list. " + (f"Your lists are {spoken_join(titles)}." if len(titles) > 1 else
                                                f"Your list is {titles[0]}." if titles else "There are no lists yet."))


def list_parts(text):
    """The note's lines, and its sections: the part before any ## heading (named None), then one per heading,
    each with its items. An item is a top-level `- [ ] text`, `- [x] text` or `- text` line."""
    lines = text.split("\n")
    _, start = frontmatter(text)
    sections = [{"name": None, "line": None, "start": start, "items": []}]
    fenced = False
    for i in range(start, len(lines)):
        line = lines[i]
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        h = HEADING.match(line)
        if h:
            if len(h.group(1)) > 1:
                sections.append({"name": h.group(2).strip(), "line": i, "start": i + 1, "items": []})
            continue
        m = LIST_ITEM.match(line)
        if m and m.group(2):
            sections[-1]["items"].append({"line": i, "text": m.group(2), "done": (m.group(1) or " ") != " "})
    for n, s in enumerate(sections):
        s["end"] = sections[n + 1]["line"] if n + 1 < len(sections) else len(lines)
    return lines, sections


def item_end(lines, i):
    """The index after item i's line and the indented lines under it."""
    j = i + 1
    while j < len(lines) and lines[j].strip() and lines[j][:1] in " \t":
        j += 1
    return j


def remove_item(lines, i):
    del lines[i:item_end(lines, i)]
    if 0 < i < len(lines) and not lines[i].strip() and not lines[i - 1].strip():
        del lines[i]


def insert_item(lines, section, line):
    """Puts an item (its line, or its line and the indented ones under it) at the end of section."""
    block = [line] if isinstance(line, str) else [*line]
    if section["items"]:
        at = item_end(lines, section["items"][-1]["line"])
        new = block + ([""] if at < len(lines) and HEADING.match(lines[at]) else [])
    else:
        at = section["end"]
        while at > section["start"] and not lines[at - 1].strip():
            at -= 1
        new = ([""] if at > 0 and lines[at - 1].strip() else []) + block + \
            ([""] if at < len(lines) and lines[at].strip() else [])
    lines[at:at] = new


def add_section(lines, name, line=None):
    """Adds a ## name section at the end of the note, with an item in it, or empty."""
    while lines and not lines[-1].strip():
        lines.pop()
    lines += ["", f"## {name}"]
    if line:
        lines += ["", *([line] if isinstance(line, str) else line)]


def cut(lines, start, end):
    """Removes lines[start:end] (a section), and the blank line that would be left doubled."""
    del lines[start:end]
    while 0 < start < len(lines) and not lines[start].strip() and not lines[start - 1].strip():
        del lines[start]


def letter_apart(a, b):
    """Whether two names differ by one letter (Mom and Mob), the way a name is misheard."""
    a, b = a.casefold(), b.casefold()
    if a == b or min(len(a), len(b)) < 3 or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long = sorted((a, b), key=len)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def near_sections(sections, name):
    """The sections a letter away from a new one, each as (its name, the new one's)."""
    return [(s["name"], name) for s in sections if s["name"] and s["name"] != name and letter_apart(s["name"], name)]


def near_note(near):
    """What to ask about sections a letter away from new ones (Mob and Mom): probably one name misheard, so merge
    them, which keeps both their items, rather than drop one. It's a question, and ends the reply, since a speaker
    listens for an answer only after one."""
    if not near:
        return ""
    if len(near) == 1:
        (old, new), = near
        return f" There's also a {old} section. Should I merge it with {new}, keeping both their items?"
    return (f" There are also {spoken_join(old for old, _ in near)} sections. Should I merge "
            f"{spoken_join(f'{old} with {new}' for old, new in near)}, keeping their items?")


def touch_updated(lines):
    if not lines or lines[0].strip() != "---":
        return
    today = datetime.date.today().isoformat()
    for i in range(1, min(len(lines), 400)):
        if lines[i].strip() in ("---", "..."):
            lines.insert(i, f"updated: {today}")
            return
        if re.match(r"^updated:", lines[i]):
            lines[i] = f"updated: {today}"
            return


def write_list(p, lines):
    touch_updated(lines)
    while len(lines) > 1 and not lines[-1].strip():
        lines.pop()
    write_text(p, "\n".join(lines) + "\n")


def save_list(agent, p, lines, subject, trailers):
    write_list(p, lines)
    commit_id = commit([p], list_author(agent), subject, trailers)
    INDEX.refresh()
    return commit_id


def list_trailers(title, via, tool, agent, **changes):
    out = [f"List: {title}"]
    for key, values in changes.items():
        out += [f"{key}: {redact(v)[0]}" for v in values]
    out += [f"Via: {via}", f"Tool: {tool}"]
    if agent not in LIST_ONLY:
        out.append(f"Agent: {agent}")
    return "\n".join(out)


def matches_of(sections, want, section=None):
    """The (section, item) pairs that are the same item as want: the open ones if any are, else the ticked ones."""
    pool = [(s, i) for s in sections if section is None or s is section for i in s["items"]
            if same(want, words(i["text"]))]
    return [m for m in pool if not m[1]["done"]] or pool


def find_item(sections, want, section=None):
    """(section, item) for the item that's the same as want, or None; open items before ticked ones."""
    found = matches_of(sections, want, section)
    return found[0] if found else None


def in_several(found):
    """Whether (section, item) pairs are under more than one section."""
    return len({id(s) for s, _ in found}) > 1


def which_one(found):
    """The question to ask when an item is under several sections."""
    places, seen = [], set()
    for s, _ in found:
        if id(s) not in seen:
            seen.add(id(s))
            places.append(f"under {s['name']}" if s["name"] else "with no section")
    return f"Which {redact(found[0][1]['text'])[0]}: the one {spoken_or(places)}?"


def lists_where(test):
    """The lists whose sections pass test."""
    return [p for p in all_lists() if test(list_parts(read_text(p))[1])]


def section_named(name):
    want = words(name)
    return lambda sections: any(s["name"] and same(want, words(s["name"])) for s in sections)


def which_list(what):
    titles = [m["title"] for m in all_lists().values()]
    if not titles:
        raise Refused("There are no lists yet.")
    raise Refused(f"Which list should {what} go on: {spoken_or(titles)}?")


def person_of(raw, section):
    """The section an item asks for: section, or the person in "necklace for Sam"."""
    if section:
        return section
    parts = re.split(r"\s+for\s+", " ".join(str(raw).split()), flags=re.I)
    return parts[-1] if len(parts) > 1 and parts[-1].strip() else ""


def list_for_adding(wanted, section):
    """The list an add that names none is for: the one list with the section every item asks for, or the only
    list there is. Refused with a question otherwise."""
    lists = all_lists()
    if len(lists) == 1:
        return next(iter(lists))
    people = [person_of(raw, section) for raw in wanted]
    if all(people):
        found = {frozenset(lists_where(section_named(person))) for person in people}
        if len(found) == 1:
            only = next(iter(found))
            if len(only) == 1:
                return next(iter(only))
    which_list("that" if len(wanted) == 1 else "those")


def locate(sections, spoken, target=None):
    """The (section, item) pairs spoken names: the same item, else the one open item it's part of ("heavy cream"
    for Heavy whipping cream). "a scarf for Ruby" is the scarf under Ruby."""
    want = words(spoken)
    found = matches_of(sections, want, target)
    if not found:
        near = [(s, i) for s in sections if target is None or s is target for i in s["items"]
                if not i["done"] and overlaps(want, words(i["text"]))]
        found = near if len(near) == 1 else []
    if not found and target is None:
        parts = re.split(r"\s+for\s+", spoken, flags=re.I)
        under = find_section(sections, parts[-1]) if len(parts) > 1 and parts[-1].strip() else None
        if under:
            return locate(sections, " for ".join(parts[:-1]), under)
    return found


def guesses(sections, spoken, target=None):
    """The open items spoken might mean, when locate finds none: the ones it's part of, when it's part of several
    ("peppers" for Bell peppers and Chile peppers), else the ones that share a word with it, most words first. At
    most three, to ask about."""
    want = words(spoken)
    pool = [(s, i) for s in sections if target is None or s is target for i in s["items"] if not i["done"]]
    close = [(s, i) for s, i in pool if overlaps(want, words(i["text"]))]
    if close:
        return close[:3]
    key = [w for w in want if w[1] not in SMALL_WORDS and w[1] not in FILLER]
    scored = [(sum(any(alike(w, h) for h in have) for w in key), s, i)
              for s, i in pool for have in [words(i["text"])]]
    scored = sorted((x for x in scored if x[0]), key=lambda x: -x[0])
    return [(s, i) for _, s, i in scored[:3]]


def did_you_mean(found):
    """The question for guesses: "Did you mean Bird's eye chiles?"."""
    texts = []
    for _, i in found:
        text = redact(i["text"])[0]
        if text not in texts:
            texts.append(text)
    return f"Did you mean {spoken_or(texts)}?"


def list_with(spoken, section=""):
    """The list an item (or several) is on, for a tick or a move that names no list. Refused with a question when
    it's on several, and when it's on none."""
    tries = [*spoken]
    if len(spoken) == 1:
        tries += [x for x in re.split(r"\s*(?:,|&|\band\b|\bplus\b)\s*", spoken[0], flags=re.I) if x.strip()]
    def holds(sections, find=locate):
        target = find_section(sections, section) if section else None
        if section and not target:
            return False
        return any(find(sections, x, target) for x in tries)

    found = lists_where(holds)
    if not found and len(spoken) == 1 and not section:
        # "take Theo off": the list with their section.
        found = lists_where(section_named(spoken[0]))
    if not found:
        # Only something like it ("thai chilies" for Bird's eye chiles): the one list that has that asks.
        near = lists_where(lambda sections: holds(sections, guesses))
        found = near if len(near) == 1 else []
    if len(found) == 1:
        return found[0]
    if found:
        raise Refused(f"Which list: {spoken_or(INDEX.meta(p)['title'] for p in found)}?")
    one = len(spoken) == 1
    raise Refused(f"{sentence(spoken_join(spoken))} {'isn' if one else 'aren'}'t on any of your lists.")


def find_section(sections, name):
    want = words(name)
    return next((s for s in sections if s["name"] and same(want, words(s["name"]))), None)


def lists(agent, via=""):
    list_via(agent, via)
    out = []
    for p, m in all_lists().items():
        _, sections = list_parts(read_text(p))
        out.append({"name": m["title"], "path": p, "aliases": m["aliases"],
                    "sections": [s["name"] for s in sections if s["name"]],
                    "items": sum(not i["done"] for s in sections for i in s["items"])})
    names = spoken_join(x["name"] for x in out)
    message = (f"You have {len(out)} lists: {names}." if len(out) > 1 else
               f"You have one list: {names}." if out else "There are no lists yet.")
    for x in out:
        if x["sections"]:
            shown = x["sections"][:8] + ([f"{len(x['sections']) - 8} more"] if len(x["sections"]) > 8 else [])
            message += f" {x['name']} has sections for {spoken_join(shown)}."
    return {"lists": out, "message": message}


def find_everywhere(item):
    """Whether an item is on any list, for a question that names none."""
    spoken = " ".join(text_arg(item, "item", 1000).split())
    places, found = [], None
    for p, m in all_lists().items():
        _, sections = list_parts(read_text(p))
        open_sections = [{**s, "items": [i for i in s["items"] if not i["done"]]} for s in sections]
        for s, i in locate(open_sections, spoken):
            found = found or redact(i["text"])[0]
            places.append({"list": m["title"], "section": s["name"]})
    if not places:
        return {"list": None, "found": None, "places": [], "message": f"No, {spoken} isn't on any of your lists."}
    where = [list_phrase(x["list"]) + (f" under {x['section']}" if x["section"] else "") for x in places]
    return {"list": places[0]["list"], "found": found, "places": places,
            "message": f"Yes, {found} is on {spoken_join(where)}."}


def read_list(agent, list="", item="", via=""):
    list_via(agent, via)
    if not str(list).strip():
        return find_everywhere(item) if str(item).strip() else lists(agent, via)
    p = find_list(list)
    title = INDEX.meta(p)["title"]
    _, sections = list_parts(read_text(p))
    shown = [{"section": s["name"], "items": [redact(i["text"])[0] for i in s["items"] if not i["done"]]}
             for s in sections]
    shown = [s for s in shown if s["items"] or s["section"]]
    out = {"list": title, "path": p, "sections": shown}
    if str(item).strip():
        spoken = " ".join(text_arg(item, "item", 1000).split())
        open_sections = [{**s, "items": [i for i in s["items"] if not i["done"]]} for s in sections]
        found = locate(open_sections, spoken)
        if found:
            s, i = found[0]
            where = f", under {s['name']}" if s["name"] else ""
            out.update(found=redact(i["text"])[0], message=f"Yes, {redact(i['text'])[0]} is on {list_phrase(title)}{where}.")
        else:
            near = [redact(i["text"])[0] for _, i in guesses(open_sections, spoken)]
            out.update(found=None, similar=near, message=f"No, {spoken} isn't on {list_phrase(title)}." +
                       (f" It has {spoken_join(near)}." if near else ""))
        return out
    count = sum(len(s["items"]) for s in shown)
    if not count:
        out["message"] = f"{sentence(list_phrase(title))} is empty."
        return out
    limit, said, parts = 20, 0, []
    for s in shown:
        take = s["items"][:max(0, limit - said)]
        said += len(take)
        if take:
            parts.append(spoken_join(take) + (f" under {s['section']}" if s["section"] else ""))
    more = f", and {count - said} more" if count > said else ""
    out["message"] = f"{sentence(list_phrase(title))} has " + "; ".join(parts) + more + "."
    return out


def item_args(item, items):
    """The items a call is about: item, or items (a list, one per entry), not both."""
    if not isinstance(item, str):
        raise Refused("item is text")
    if items is None:
        items = []
    if not isinstance(items, list) or not all(isinstance(x, str) for x in items):
        raise Refused("items is a list of items, one per entry")
    items = [x for x in items if x.strip()]
    if item.strip() and items:
        raise Refused("give item or items, not both")
    if len(items) > MAX_ITEMS:
        raise Refused(f"that's more than {MAX_ITEMS} items at once")
    if not item.strip() and not items:
        raise Refused("item can't be empty")
    return items or [item]


def where_of(section):
    return f" under {section}" if section else ""


def add_one(lines, flat, raw, section):
    """Adds one item to the list's lines, unless it's there already. What happened: its status (added, already or
    back), the item and its section as written, items like it (similar), and sections a letter away from a new
    one (near)."""
    text = clean_item(raw)
    name = clean_section(section) if section else ""
    _, sections = list_parts("\n".join(lines))
    has_sections = any(s["name"] for s in sections)
    has_items = any(s["items"] for s in sections)
    if flat and name:
        text, name = f"{text} for {name}", ""
    elif not name and not flat and (has_sections or not has_items):
        # "necklace for Sam": a section, on a list that has them or is empty.
        parts = re.split(r"\s+for\s+", text, flags=re.I)
        if len(parts) > 1 and parts[-1].strip():
            text, name = clean_item(" for ".join(parts[:-1])), clean_section(parts[-1])
    target = find_section(sections, name) if name else None
    done = {"item": text, "section": (target["name"] if target else name) or None, "similar": [], "near": []}
    hit = find_item(sections, words(text), target) if (target or not name) else None
    if hit:
        s, i = hit
        if not i["done"]:
            return {**done, "status": "already", "item": redact(i["text"])[0], "section": s["name"]}
        # Ticked in Obsidian and not swept out yet: put it back.
        lines[i["line"]] = re.sub(r"\[[xX]\]", "[ ]", lines[i["line"]], count=1)
        return {**done, "status": "back", "item": i["text"], "section": s["name"]}
    pool = [i for s in sections if target is None or s is target for i in s["items"] if not i["done"]]
    done["similar"] = [redact(i["text"])[0] for i in pool if overlaps(words(text), words(i["text"]))]
    line = f"- [ ] {text}"
    if target:
        insert_item(lines, target, line)
    elif name:
        done["near"] = near_sections(sections, name)
        add_section(lines, name, line)
    else:
        insert_item(lines, sections[0], line)
    return {**done, "status": "added"}


def add_message(title, done, phrase=None):
    """One reply for everything an add did."""
    phrase = phrase or list_phrase(title)
    added = [d for d in done if d["status"] == "added"]
    already = [d for d in done if d["status"] == "already"]
    back = [d for d in done if d["status"] == "back"]
    similar, near = [], []
    for d in done:
        similar += [x for x in d["similar"] if x not in similar and x not in [a["item"] for a in added]]
        near += [x for x in d["near"] if x not in near]

    def names(group):
        places = {}
        for d in group:
            places.setdefault(d["item"], []).append(d["section"])
        return spoken_join(t + (f" under {spoken_join(s for s in ss if s)}" if any(ss) else "")
                           for t, ss in places.items())

    tail = (f" It also has {spoken_join(similar[:5])}." if similar else "") + near_note(near)
    if len(done) == 1:
        d = done[0]
        where = f", under {d['section']}" if d["section"] else ""
        out = {"added": f"Added {d['item']} to {phrase}{where}.",
               "already": f"{sentence(d['item'])} is already on {phrase}{where}.",
               "back": f"{sentence(d['item'])} was ticked off; it's back on {phrase}{where}."}[d["status"]]
        return out + tail
    out, said = [], False
    if added:
        out.append(f"Added {names(added)} to {phrase}.")
        said = True
    if back:
        one = len(back) == 1
        out.append(f"{sentence(names(back))} {'was' if one else 'were'} ticked off, and {'is' if one else 'are'} "
                   f"back on {'it' if said else phrase}.")
        said = True
    if already:
        out.append(f"{sentence(names(already))} {'is' if len(already) == 1 else 'are'} already on "
                   f"{'it' if said else phrase}.")
    return " ".join(out) + tail


def add_to_list(agent, list="", item="", items=None, section="", message="", via=""):
    via = list_via(agent, via)
    wanted = item_args(item, items)
    section = text_arg(section, "section", 1000, empty=True).strip()
    message = optional_message(message)
    p = find_list(list) if str(list).strip() else list_for_adding(wanted, section)
    meta = INDEX.meta(p)
    title = meta["title"]
    lines, _ = list_parts(read_text(p))
    done = [add_one(lines, is_flat(meta), raw, section) for raw in wanted]
    changed = [d["item"] for d in done if d["status"] in ("added", "back")]
    out = {"list": title, "path": p, "items": [{k: d[k] for k in ("item", "status", "section")} for d in done],
           "similar": [x for d in done for x in d["similar"]][:5], "message": add_message(title, done)}
    near = [x for d in done for x in d["near"]]
    if near:
        out["near_sections"] = [name for name, _ in near]
    statuses = {d["status"] for d in done}
    out["status"] = done[0]["status"] if len(done) == 1 else "added" if "added" in statuses else \
        "back" if "back" in statuses else "already"
    out["item"], out["section"] = done[0]["item"], done[0]["section"]
    if changed:
        count_write(agent)
        subject = message or (f"Add {spoken_join(changed)} to {title}" if len(changed) <= 3 else
                              f"Add {len(changed)} items to {title}")
        out["commit"] = save_list(agent, p, lines, subject,
                                  list_trailers(title, via, "add_to_list", agent, Added=changed))
    return out


def tick_one(lines, spoken, target_name):
    """Removes the item that matches spoken: its status, the item and section, and a question to ask. The status
    is removed, missing, which (it's under several sections) or maybe (only items like it are there)."""
    _, sections = list_parts("\n".join(lines))
    target = find_section(sections, target_name) if target_name else None
    found = locate(sections, spoken, target)
    if not found:
        near = guesses(sections, spoken, target)
        if near:
            return {"status": "maybe", "item": spoken, "section": None, "ask": did_you_mean(near),
                    "maybe": [redact(i["text"])[0] for _, i in near]}
        return {"status": "missing", "item": spoken, "section": None}
    if in_several(found):
        return {"status": "which", "item": spoken, "section": None, "ask": which_one(found)}
    s, i = found[0]
    remove_item(lines, i["line"])
    return {"status": "removed", "item": i["text"], "section": s["name"]}


def tick_off_list(agent, list="", item="", items=None, section="", dropped=False, with_items=False, message="",
                  via=""):
    via = list_via(agent, via)
    dropped, with_items = flag_arg(dropped, "dropped"), flag_arg(with_items, "with_items")
    message = optional_message(message)
    section = text_arg(section, "section", 1000, empty=True).strip()
    if isinstance(item, str) and not item.strip() and not items and section:
        return drop_section(agent, via, list, section, with_items, message)
    wanted = [" ".join(x.split()) for x in item_args(item, items)]
    p = find_list(list) if str(list).strip() else list_with(wanted, section)
    title = INDEX.meta(p)["title"]
    lines, sections = list_parts(read_text(p))
    name = ""
    if section:
        name = clean_section(section)
        if not find_section(sections, name):
            return {"list": title, "path": p, "status": "missing", "items": [],
                    "message": f"{sentence(list_phrase(title))} has no {section} section."}
    done = [tick_one(lines, spoken, name) for spoken in wanted]
    if len(wanted) == 1 and done[0]["status"] in ("missing", "maybe") and not name and find_section(sections, wanted[0]):
        # "take Theo off the Christmas list": their section.
        return drop_section(agent, via, title, wanted[0], with_items, message)
    if len(wanted) == 1 and done[0]["status"] in ("missing", "maybe"):
        # "milk and eggs" as one item, when each of them is on the list.
        parts = [x for x in re.split(r"\s*(?:,|&|\band\b|\bplus\b)\s*", wanted[0], flags=re.I) if x.strip()]
        if len(parts) > 1:
            trial = lines[:]
            split = [tick_one(trial, part, name) for part in parts]
            if all(d["status"] in ("removed", "which") for d in split) and any(d["status"] == "removed" for d in split):
                lines[:], done = trial, split
    which = [d["ask"] for d in done if d["status"] == "which"]
    if which:
        raise Refused(which[0])
    removed = [(d["item"], d["section"]) for d in done if d["status"] == "removed"]
    # Only items like it: ask about the first, last, and count the others as not there.
    maybe = [d for d in done if d["status"] == "maybe"]
    missing = [d["item"] for d in done if d["status"] == "missing" or any(d is m for m in maybe[1:])]
    phrase = list_phrase(title)
    out = []
    if removed:
        out.append(f"{'Took' if dropped else 'Ticked'} {spoken_join(redact(t)[0] for t, _ in removed)} off {phrase}.")
    if missing:
        verb = "isn't" if len(missing) == 1 else "aren't"
        out.append(f"{sentence(spoken_join(missing))} {verb} on {'it' if removed else phrase}.")
    if maybe:
        out.append(maybe[0]["ask"])
    items = [{"item": redact(d["item"])[0], "status": d["status"], "section": d["section"],
              **({"maybe": d["maybe"]} if "maybe" in d else {})} for d in done]
    result = {"list": title, "path": p, "items": items, "message": " ".join(out),
              "status": "removed" if removed else "maybe" if maybe else "missing"}
    if removed:
        result["item"], result["section"] = redact(removed[0][0])[0], removed[0][1]
        count_write(agent)
        texts = [t for t, _ in removed]
        verb = "Drop" if dropped else "Tick"
        subject = message or (f"{verb} {spoken_join(texts)} off {title}" if len(texts) <= 3 else
                              f"{verb} {len(texts)} items off {title}")
        result["commit"] = save_list(agent, p, lines, subject, list_trailers(
            title, via, "tick_off_list", agent, **{"Dropped" if dropped else "Removed": texts}))
    return result


def drop_section(agent, via, list, section, with_items, message):
    """Takes a section off a list. One with items still on it goes only with with_items: otherwise the answer is
    a question."""
    name = clean_section(section)
    p = find_list(list) if str(list).strip() else None
    if p is None:
        found = lists_where(section_named(name))
        if len(found) != 1:
            if found:
                raise Refused(f"Which list: {spoken_or(INDEX.meta(q)['title'] for q in found)}?")
            raise Refused(f"None of your lists has a {name} section.")
        p = found[0]
    title = INDEX.meta(p)["title"]
    phrase = list_phrase(title)
    lines, sections = list_parts(read_text(p))
    s = find_section(sections, name)
    if not s:
        return {"list": title, "path": p, "status": "missing", "items": [],
                "message": f"{sentence(phrase)} has no {name} section."}
    still = [redact(i["text"])[0] for i in s["items"] if not i["done"]]
    if still and not with_items:
        more = f" and {len(still) - 5} more" if len(still) > 5 else ""
        raise Refused(f"{s['name']} still has {spoken_join(still[:5])}{more} on {phrase}. "
                      f"Should I take {'that' if len(still) == 1 else 'those'} off too?")
    cut(lines, s["line"], s["end"])
    count_write(agent)
    commit_id = save_list(agent, p, lines, message or f"Take {s['name']} off {title}", list_trailers(
        title, via, "tick_off_list", agent, **{"Dropped-section": [s["name"]],
                                               "Dropped": [i["text"] for i in s["items"] if not i["done"]],
                                               "Removed": [i["text"] for i in s["items"] if i["done"]]}))
    return {"list": title, "path": p, "status": "removed", "section": s["name"], "commit": commit_id,
            "items": [{"item": t, "status": "removed", "section": s["name"]} for t in still],
            "message": f"Took {s['name']} off {phrase}" + (f", with {spoken_join(still)}" if still else "") + "."}


def item_prefix(line):
    return re.match(r"^[-*+][ \t]+(?:\[[ xX]\][ \t]+)?", line).group(0)


def rename_on_list(agent, list="", old="", new="", message="", via=""):
    """Renames a section (merging it into one that has the new name already), an item, or the list itself."""
    via = list_via(agent, via)
    p = find_list(list)
    meta = INDEX.meta(p)
    title = meta["title"]
    phrase = list_phrase(title)
    old = " ".join(text_arg(old, "old", 300).split())
    new = " ".join(text_arg(new, "new", 300).split())
    message = optional_message(message)
    lines, sections = list_parts(read_text(p))
    s = find_section(sections, old)
    if s:
        return rename_section(agent, via, p, title, lines, sections, s, clean_section(new), message)
    found = locate(sections, old)
    if found:
        if in_several(found):
            raise Refused(which_one(found))
        s, i = found[0]
        was, to = redact(i["text"])[0], clean_item(new)
        if to == i["text"]:
            return {"list": title, "path": p, "status": "same", "message": f"It's already called {to}."}
        twin = next((j for j in s["items"] if j is not i and same(words(to), words(j["text"]))), None)
        if twin:
            remove_item(lines, i["line"])
            said = f"{sentence(redact(twin['text'])[0])} was already on {phrase}, so I took {was} off."
        else:
            lines[i["line"]] = item_prefix(lines[i["line"]]) + to
            said = f"Renamed {was} to {to} on {phrase}."
        count_write(agent)
        commit_id = save_list(agent, p, lines, message or f"Rename {i['text']} to {to} on {title}", list_trailers(
            title, via, "rename_on_list", agent, Renamed=[f"{i['text']} -> {to}"]))
        return {"list": title, "path": p, "status": "renamed", "item": to, "commit": commit_id, "message": said}
    if any(same(name_words(old), name_words(n)) for n in [title, *meta["aliases"]]):
        return rename_list(agent, via, p, title, lines, clean_list_name(new), message)
    near = guesses(sections, old)
    raise Refused(did_you_mean(near) if near else f"{sentence(phrase)} has no {old} on it.")


def rename_section(agent, via, p, title, lines, sections, s, to, message):
    phrase = list_phrase(title)
    other = next((x for x in sections if x is not s and x["name"] and same(words(to), words(x["name"]))), None)
    if not other:
        if to == s["name"]:
            return {"list": title, "path": p, "status": "same", "message": f"It's already called {to}."}
        heading = HEADING.match(lines[s["line"]])
        lines[s["line"]] = f"{heading.group(1)} {to}"
        said = f"Renamed {s['name']} to {to} on {phrase}."
    else:
        # Merge: s's items go under other, unless they're there already.
        blocks = [(i["text"], lines[i["line"]:item_end(lines, i["line"])]) for i in s["items"]]
        cut(lines, s["line"], s["end"])
        moved, twins = [], []
        for text, block in blocks:
            _, now = list_parts("\n".join(lines))
            into = find_section(now, other["name"])
            if find_item(now, words(text), into):
                twins.append(redact(text)[0])
                continue
            insert_item(lines, into, block)
            moved.append(redact(text)[0])
        said = f"Merged {s['name']} into {other['name']} on {phrase}" + \
            (f", moving {spoken_join(moved)}" if moved else "") + "."
        if twins:
            one = len(twins) == 1
            said += f" {sentence(spoken_join(twins))} {'was' if one else 'were'} already under {other['name']}."
        to = other["name"]
    count_write(agent)
    commit_id = save_list(agent, p, lines, message or f"Rename {s['name']} to {to} on {title}", list_trailers(
        title, via, "rename_on_list", agent, Renamed=[f"{s['name']} -> {to}"]))
    return {"list": title, "path": p, "status": "renamed", "section": to, "commit": commit_id, "message": said}


def rename_list(agent, via, p, title, lines, to, message):
    if to == title:
        return {"list": title, "path": p, "status": "same", "message": f"It's already called {to}."}
    for q, m in all_lists().items():
        if q != p and any(same(name_words(to), name_words(n)) for n in [m["title"], *m["aliases"]]):
            raise Refused(f"There's already {list_phrase(m['title'])}.")
    target = clean_path(f"{LISTS_DIR}/{to}.md")
    if target.lower() == p.lower():
        raise Refused(f"{list_phrase(title)} only differs from {to} in its capitals; rename it in Obsidian")
    check_new_path(target, {q: b for q, b in INDEX.notes.items() if q != p})
    for n, line in enumerate(lines):
        h = HEADING.match(line)
        if h and len(h.group(1)) == 1 and h.group(2).strip() == title:
            lines[n] = f"# {to}"
            break
    linkers = linkers_of(p)
    count_write(agent)
    write_list(p, lines)
    updated = relink_move(p, target, linkers)
    commit_id = commit([p, target, *updated], list_author(agent), message or f"Rename the {title} list to {to}",
                       list_trailers(to, via, "rename_on_list", agent, Renamed=[f"{title} -> {to}"]))
    INDEX.refresh()
    return {"list": to, "path": target, "moved_from": p, "status": "renamed", "commit": commit_id,
            "message": f"Renamed {list_phrase(title)} to {to}."}


def move_on_list(agent, list="", item="", to_section="", to_list="", message="", via=""):
    """Moves an item to another section, another list, or both."""
    via = list_via(agent, via)
    spoken = " ".join(text_arg(item, "item", 1000).split())
    section = text_arg(to_section, "to_section", 1000, empty=True).strip()
    to_list = text_arg(to_list, "to_list", 300, empty=True).strip()
    message = optional_message(message)
    if not section and not to_list:
        raise Refused(f"Where should {spoken} go: under whom, or on which list?")
    src = find_list(list) if str(list).strip() else list_with([spoken])
    dst = find_list(to_list) if to_list else src
    src_title, dst_meta = INDEX.meta(src)["title"], INDEX.meta(dst)
    dst_title = dst_meta["title"]
    flat = is_flat(dst_meta)
    name = clean_section(section) if section and not flat else ""
    src_lines, src_sections = list_parts(read_text(src))
    found = locate(src_sections, spoken)
    if not found:
        near = guesses(src_sections, spoken)
        raise Refused(did_you_mean(near) if near else f"{sentence(spoken)} isn't on {list_phrase(src_title)}.")
    if in_several(found) and dst == src and name:
        # "the scarf is for Theo": the one that isn't under Theo already.
        found = [(s, i) for s, i in found if not (s["name"] and same(words(name), words(s["name"])))] or found
    if in_several(found):
        raise Refused(which_one(found))
    s, i = found[0]
    text, was = i["text"], s["name"]
    if dst == src and (not name or (was and same(words(name), words(was)))):
        return {"list": src_title, "path": src, "status": "same", "item": redact(text)[0],
                "message": f"{sentence(redact(text)[0])} is already{where_of(was)} on {list_phrase(src_title)}."}
    if not section and not flat and dst != src:
        name = was or ""
    block = src_lines[i["line"]:item_end(src_lines, i["line"])]
    remove_item(src_lines, i["line"])
    dst_lines = src_lines if dst == src else list_parts(read_text(dst))[0]
    _, dst_sections = list_parts("\n".join(dst_lines))
    target = find_section(dst_sections, name) if name else None
    near = []
    shown = redact(text)[0]
    twin = find_item(dst_sections, words(text), target) if (target or not name) else None
    if twin:
        said = f"{sentence(shown)} was already" + where_of(target["name"] if target else None) + \
            f" on {list_phrase(dst_title)}, so I took the other one off."
    else:
        if target:
            insert_item(dst_lines, target, block)
        elif name:
            near = near_sections(dst_sections, name)
            add_section(dst_lines, name, block)
        else:
            insert_item(dst_lines, dst_sections[0], block)
        to = target["name"] if target else name
        if dst == src:
            said = f"Moved {shown} from {was or 'the top'} to {to} on {list_phrase(src_title)}."
        else:
            said = f"Moved {shown} from {list_phrase(src_title)} to {list_phrase(dst_title)}" + \
                (f", under {to}" if to else "") + "."
        said += near_note(near)
    where_to = (target["name"] if target else name) or "no section"
    if dst == src:
        moved = f"{text} ({was or 'no section'} -> {where_to})"
        changes = {"Moved": [moved]}
    else:
        moved = f"{text} ({src_title}" + (f" / {was}" if was else "") + f" -> {dst_title}" + \
            (f" / {where_to}" if name else "") + ")"
        changes = {"Moved": [moved], "To-list": [dst_title]}
    count_write(agent)
    write_list(src, src_lines)
    if dst != src:
        write_list(dst, dst_lines)
    subject = message or (f"Move {text} on {src_title}" if dst == src else f"Move {text} from {src_title} to {dst_title}")
    commit_id = commit(sorted({src, dst}), list_author(agent), subject,
                       list_trailers(src_title, via, "move_on_list", agent, **changes))
    INDEX.refresh()
    return {"list": dst_title, "path": dst, "status": "moved", "item": shown, "section": (target["name"] if target
            else name) or None, "commit": commit_id, "message": said}


def archive_list(agent, list="", with_items=False, message="", via=""):
    """Moves a list that's done with to LIST_ARCHIVE and takes it off the hub. One with items still on it goes
    only with with_items: otherwise the answer is a question."""
    via = list_via(agent, via)
    with_items = flag_arg(with_items, "with_items")
    message = optional_message(message)
    p = find_list(list)
    title = INDEX.meta(p)["title"]
    phrase = list_phrase(title)
    _, sections = list_parts(read_text(p))
    still = [redact(i["text"])[0] for s in sections for i in s["items"] if not i["done"]]
    if still and not with_items:
        more = f" and {len(still) - 5} more" if len(still) > 5 else ""
        raise Refused(f"{sentence(phrase)} still has {spoken_join(still[:5])}{more} on it. Should I archive it anyway?")
    target = clean_path(f"{LIST_ARCHIVE}/{title}.md")
    if target in INDEX.notes or (VAULT / target).exists():
        target = clean_path(f"{LIST_ARCHIVE}/{title} {datetime.date.today().isoformat()}.md")
    check_new_path(target, INDEX.notes)
    linkers = [q for q in linkers_of(p) if q != LISTS_HUB]
    count_write(agent)
    changed = []
    if LISTS_HUB in INDEX.notes:
        hub = read_text(LISTS_HUB).split("\n")

        def links_here(line):
            m = LINK_LINE.match(line)
            w = WIKILINK.fullmatch(m.group(1)) if m else None
            return bool(w) and INDEX.resolve(w.group(2).strip(), LISTS_HUB) == p

        kept = [line for line in hub if not links_here(line)]
        if kept != hub:
            touch_updated(kept)
            write_text(LISTS_HUB, "\n".join(kept))
            changed.append(LISTS_HUB)
    updated = relink_move(p, target, linkers)
    commit_id = commit([p, target, *changed, *updated], list_author(agent), message or f"Archive the {title} list",
                       list_trailers(title, via, "archive_list", agent, Archived=[target]))
    INDEX.refresh()
    return {"list": title, "path": target, "moved_from": p, "status": "archived", "commit": commit_id,
            "message": f"Archived {phrase}."}


# Recipes: a note tagged recipe is one recipe; in a note called Recipe Book
# (or tagged recipe-book), each heading with a list under it is one. The
# ingredients are the list under an Ingredients heading, or else the first
# list. Only these are readable through find_recipe, by any caller.
RECIPE_TAGS = {"recipe", "recipes"}
RECIPE_BOOKS = {"recipe book", "recipes", "cookbook"}
RECIPE_STOP = {stem(w) for w in ("recipe", "recipes", "thing", "things", "stuff", "ingredient", "ingredients", "for",
                                  "make", "making", "my", "the", "some", "everything", "what", "need", "to", "a", "an")}
MAX_INGREDIENTS = 60


def recipe_block(lines, start, end):
    """The ingredients between start and end: the list under an Ingredients heading, or else the first list."""
    begin = start
    for i in range(start, end):
        h = HEADING.match(lines[i])
        if h and "ingredient" in h.group(2).lower():
            begin = i + 1
            break
    out, started = [], False
    for i in range(begin, end):
        line = lines[i]
        if HEADING.match(line) and started:
            break
        m = LIST_ITEM.match(line.strip()) if line.strip() else None
        if m and m.group(2) and not line[:1].isspace():
            out.append(m.group(2))
            started = True
        elif started and line.strip() and not line[:1].isspace():
            break
        if len(out) >= MAX_INGREDIENTS:
            break
    return out


def book_recipes(p, lines, start):
    """The recipes in a recipe book: each heading with a list right under it, or an Ingredients heading right
    under it. Headings inside a recipe (Steps, Notes) are part of it, not recipes of their own."""
    heads = [(i, len(h.group(1)), h.group(2).strip()) for i in range(start, len(lines))
             if (h := HEADING.match(lines[i]))]
    out, stack = [], []
    for n, (i, level, text) in enumerate(heads):
        while stack and stack[-1][0] >= level:
            stack.pop()
        found = []
        if not any(is_recipe for _, is_recipe in stack) and "ingredient" not in text.lower():
            following = heads[n + 1][0] if n + 1 < len(heads) else len(lines)
            found = recipe_block(lines, i + 1, following)
            if not found:
                children = []
                for j, lv, t in heads[n + 1:]:
                    if lv <= level:
                        break
                    children.append((j, lv, t))
                top = min((lv for _, lv, _ in children), default=None)
                for k, (j, lv, t) in enumerate(children):
                    if lv == top and "ingredient" in t.lower():
                        after = children[k + 1][0] if k + 1 < len(children) else following_end(heads, n, lines)
                        found = recipe_block(lines, j + 1, after)
                        break
            if found:
                out.append({"title": text, "path": p, "ingredients": found})
        stack.append((level, bool(found)))
    return out


def following_end(heads, n, lines):
    """Where heading n's section ends: the next heading at its level or above, or the end of the note."""
    level = heads[n][1]
    return next((j for j, lv, _ in heads[n + 1:] if lv <= level), len(lines))


def recipes():
    out = []
    for p in sorted(INDEX.notes):
        if in_lists(p):
            continue
        m = INDEX.meta(p)
        tags = {t.lower().split("/")[-1] for t in m["tags"]}
        book = m["title"].lower() in RECIPE_BOOKS or "recipe-book" in tags
        if not (book or tags & RECIPE_TAGS):
            continue
        lines = m["text"].split("\n")
        _, start = frontmatter(m["text"])
        if book:
            out += book_recipes(p, lines, start)
        else:
            out.append({"title": m["title"], "path": p, "ingredients": recipe_block(lines, start, len(lines))})
    return out


def find_recipe(agent, query="", via=""):
    list_via(agent, via)
    raw = " ".join(text_arg(query, "query", 300).split())
    want = [w for w in words(raw) if w[0] not in RECIPE_STOP]
    if not want:
        raise Refused("Which recipe?")
    found = []
    for r in recipes():
        have = words(r["title"])
        score = 3 if same(want, have) else 2 if overlaps(want, have) else \
            1 if {s for s, _ in want} & {s for s, _ in have} else 0
        if score:
            found.append((score, r))
    found.sort(key=lambda f: (-f[0], f[1]["title"].lower()))
    shown = [{"title": r["title"], "path": r["path"], "match": ("exact", "close", "related")[3 - score],
              "ingredients": [redact(x)[0] for x in r["ingredients"]]} for score, r in found[:3]]
    if shown:
        message = f"Found {spoken_join(r['title'] for r in shown)} in your recipes."
    else:
        message = f"There's no recipe for {raw} in your notes."
    return {"query": raw, "recipes": shown, "message": message}


def create_list(agent, name="", aliases=None, sections=None, items=None, separate=False, message="", via=""):
    """Starts a list, or adds to the one that has that name already; either way with its sections (empty ones,
    a person each) and items (which can say their section, "a scarf for Sam"). A name that shares a word with
    another list's (Christmas Shopping and Christmas Ideas) is answered with a question, unless separate."""
    via = list_via(agent, via)
    title = clean_list_name(name)
    if aliases is None:
        aliases = []
    if not isinstance(aliases, list) or len(aliases) > 5:
        raise Refused("aliases is a list of up to 5 other names")
    others = [clean_list_name(a, "alias") for a in aliases]
    heads = [clean_section(s) for s in names_arg(sections, "sections")]
    wanted = names_arg(items, "items")
    separate = flag_arg(separate, "separate")
    message = optional_message(message)
    lists = all_lists()
    p = next((q for q, m in lists.items() if any(same(name_words(x), name_words(n))
                                                 for x in [title, *others] for n in [m["title"], *m["aliases"]])), None)
    if p is None and not separate:
        close = [m["title"] for m in lists.values() if any(shares_name(title, n) for n in [m["title"], *m["aliases"]])]
        if len(close) == 1:
            raise Refused(f"You already have {list_phrase(close[0])}. Should I use it, or start a separate "
                          f"{title} list?")
        if close:
            raise Refused(f"You already have the {spoken_join(close)} lists. Should I use one of those, or start a "
                          f"separate {title} list?")
    created = p is None
    if created:
        p = clean_path(f"{LISTS_DIR}/{title}.md")
        check_new_path(p, INDEX.notes)
        today = datetime.date.today().isoformat()
        source = message or SOURCES.get(via, via)
        lines = (f"---\ntags: [list]\naliases: [{', '.join(others)}]\nsource: {source}\nupdated: {today}\n---\n"
                 f"# {title}\n").split("\n")
        flat = False
    else:
        meta = INDEX.meta(p)
        title, flat = meta["title"], is_flat(meta)
        lines, _ = list_parts(read_text(p))
    _, before = list_parts("\n".join(lines))
    had = {s["name"] for s in before if s["name"]}
    near = []
    for h in heads:
        _, now = list_parts("\n".join(lines))
        if not flat and not find_section(now, h):
            near += [x for x in near_sections(now, h) if x not in near]
            add_section(lines, h)
    done = [add_one(lines, flat, raw, "") for raw in wanted]
    near += [x for d in done for x in d["near"] if x not in near]
    _, after = list_parts("\n".join(lines))
    new_heads = [s["name"] for s in after if s["name"] and s["name"] not in had]
    added = [d["item"] for d in done if d["status"] in ("added", "back")]
    phrase = list_phrase(title)
    if created:
        said = f"Started a list called {title}" + (f", with sections for {spoken_join(new_heads)}" if new_heads else "")
        said += "."
    else:
        said = f"You already have {phrase}." + (f" I added sections for {spoken_join(new_heads)}." if new_heads else "")
    if done:
        said += " " + add_message(title, [{**d, "near": []} for d in done], phrase="it")
    said += near_note(near)
    trailers = list_trailers(title, via, "create_list", agent, **{"Added-section": new_heads, "Added": added})
    out = {"list": title, "path": p, "status": "created" if created else "exists", "added_sections": new_heads,
           "sections": [s["name"] for s in after if s["name"]], "message": said,
           "items": [{k: d[k] for k in ("item", "status", "section")} for d in done]}
    if near:
        out["near_sections"] = [name for name, _ in near]
    if created:
        count_write(agent)
        write_list(p, lines)
        link = f"- [[{title}]]"
        if LISTS_HUB in INDEX.notes:
            hub = read_text(LISTS_HUB).rstrip("\n").split("\n")
            if link not in hub:
                hub += ([] if LIST_ITEM.match(hub[-1]) else [""]) + [link]
                touch_updated(hub)
                write_text(LISTS_HUB, "\n".join(hub) + "\n")
        else:
            write_text(LISTS_HUB, f"---\ntags: []\nsource: {source}\nupdated: {today}\n---\n# Lists\n\n"
                                  f"Justin's lists, one note each. They change through the list operations (the "
                                  f"agents' list tools, and Home Assistant by voice); the vault's AGENTS.md says "
                                  f"how.\n\n{link}\n")
        out["commit"] = commit([p, LISTS_HUB], list_author(agent), message or f"Start the {title} list", trailers)
        INDEX.refresh()
    elif new_heads or added:
        count_write(agent)
        what = ([f"{len(new_heads)} section{'s' if len(new_heads) != 1 else ''}"] if new_heads else []) + \
            ([f"{len(added)} item{'s' if len(added) != 1 else ''}"] if added else [])
        out["commit"] = save_list(agent, p, lines, message or f"Add {' and '.join(what)} to {title}", trailers)
    return out


def sweep_lists():
    """Removes what was ticked in Obsidian from each list note that's been quiet for LIST_SWEEP_MINUTES."""
    swept = []
    for p, m in all_lists().items():
        lines, sections = list_parts(read_text(p))
        done = [i for s in sections for i in s["items"] if i["done"]]
        if not done:
            continue
        change = last_change(p)
        if change and time.time() - datetime.datetime.fromisoformat(change["date"]).timestamp() \
                < LIST_SWEEP_MINUTES * 60:
            continue
        for i in sorted(done, key=lambda i: -i["line"]):
            remove_item(lines, i["line"])
        touch_updated(lines)
        write_text(p, "\n".join(lines) + ("" if lines[-1:] == [""] else "\n"))
        title = m["title"]
        trailers = "\n".join([f"List: {title}"] + [f"Removed: {redact(i['text'])[0]}" for i in done]
                             + ["Via: obsidian", "Tool: sweep"])
        commit([p], SWEEP_AUTHOR, f"Clear what was ticked off {title}", trailers)
        swept.append(p)
    if swept:
        INDEX.refresh()
    return swept


OPS = {f.__name__: f for f in (search_notes, read_note, list_notes, backlinks, note_history,
                                create_note, append_to_note, replace_in_note, rewrite_note, move_note,
                                lists, read_list, add_to_list, tick_off_list, create_list, rename_on_list,
                                move_on_list, archive_list, find_recipe)}
LOCK = threading.Lock()


def handle(agent, request):
    if not isinstance(request, dict) or request.get("op") not in OPS:
        raise Refused(f"unknown request; the operations are {', '.join(OPS)}")
    if agent in LIST_ONLY and request["op"] not in LIST_OPS:
        raise Refused(f"this caller may only use the list operations ({', '.join(LIST_OPS)})")
    args = request.get("args") or {}
    if not isinstance(args, dict):
        raise Refused("args is an object")
    fn = OPS[request["op"]]
    with LOCK:
        settle()
        INDEX.refresh()
        try:
            return fn(agent, **args)
        except TypeError as err:
            raise Refused(f"{request['op']} doesn't take those arguments ({err})") from None


# Server ------------------------------------------------------------------------

def callers(variable):
    out = {}
    for entry in os.environ.get(variable, "").split(","):
        if "=" in entry:
            uid, name = entry.split("=", 1)
            out[int(uid)] = name.strip()
    return out


def agents_by_uid():
    """uid -> name for every caller: the agents, then the callers that may only use the list operations."""
    agents, list_only = callers("NOTES_AGENTS"), callers("NOTES_LIST_CALLERS")
    clash = (set(agents) & set(list_only)) | (set(agents.values()) & set(list_only.values()))
    if clash:
        raise SystemExit(f"notes: {sorted(map(str, clash))} is both an agent and a list-only caller")
    LIST_ONLY.clear()
    LIST_ONLY.update(list_only.values())
    return {**agents, **list_only}


def status(**fields):
    path = STATE_DIR / "status.json"
    try:
        current = json.loads(path.read_text())
    except (OSError, ValueError):
        current = {}
    current.update(fields)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(current, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def serve_one(conn, agents):
    try:
        conn.settimeout(DEADLINE)
        pid, uid, gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        agent = agents.get(uid)
        # Read the request even from a caller that's refused: closing with it
        # unread would reset the connection before the reply arrives.
        data = b""
        while not data.endswith(b"\n") and len(data) <= MAX_REQUEST:
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
        if agent is None:
            reply = {"ok": False, "error": "this caller isn't one of the agents, so the vault refuses it"}
        else:
            try:
                if len(data) > MAX_REQUEST:
                    raise Refused("that request is too big")
                try:
                    request = json.loads(data.decode("utf-8"))
                except ValueError:
                    raise Refused("the request isn't JSON") from None
                reply = {"ok": True, "result": handle(agent, request)}
            except Refused as err:
                reply = {"ok": False, "error": str(err)}
            except Exception as err:  # noqa: BLE001 - the agent gets a reason, the journal the detail
                print(f"notes: {type(err).__name__}: {err}", file=sys.stderr)
                reply = {"ok": False, "error": "the vault service hit an error; nothing was changed by this request"}
        conn.sendall(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
    except (OSError, socket.timeout):
        pass
    finally:
        conn.close()


def watch():
    while True:
        time.sleep(WATCH_SECONDS)
        try:
            with LOCK:
                settle()
                notes = len(INDEX.refresh())
                sweep_lists()
            status(last_ok=now_iso(), notes=notes)
        except Exception as err:  # noqa: BLE001 - keep watching; status says what went wrong
            print(f"notes: watching the vault: {err}", file=sys.stderr)
            status(last_error=str(err)[:300], last_error_at=now_iso())


def listener():
    if os.environ.get("LISTEN_FDS") == "1" and os.environ.get("LISTEN_PID") == str(os.getpid()):
        return socket.socket(fileno=3)
    path = os.environ["NOTES_LISTEN"]
    if os.path.exists(path):
        os.unlink(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(path)
    os.chmod(path, 0o660)
    sock.listen(16)
    return sock


def main():
    os.umask(0o077)
    agents = agents_by_uid()
    init_repo()
    with LOCK:
        settle()
        INDEX.refresh()
    status(started=now_iso(), last_ok=now_iso(), notes=len(INDEX.notes))
    threading.Thread(target=watch, daemon=True).start()
    sock = listener()
    while True:
        conn, _ = sock.accept()
        threading.Thread(target=serve_one, args=(conn, agents), daemon=True).start()


if __name__ == "__main__":
    main()
