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
the list operations; see "Lists" below. His recipes are notes tagged recipe,
which the recipe operations read, print, add to a list and note changes on;
see "Recipes". NOTES_LIST_CALLERS names the callers that may use those and
nothing else: the lists gateway, Home Assistant's way in.

Environment: VAULT, STATE_DIR (status.json), NOTES_AGENTS (uid=name,...),
NOTES_LIST_CALLERS (uid=name,...), NOTES_PATTERNS (the Jev server),
WATCH_SECONDS (10), WRITES_PER_HOUR (120), MAX_NOTE_BYTES (262144),
NOTES_LISTS_DIR (02. Areas/Lists), NOTES_LIST_ARCHIVE (07. Archive/Lists),
LIST_SWEEP_MINUTES (10), NOTES_PRINT_SOCKET (the recipe print service's socket;
printing is off without it), PRINTS_PER_HOUR (20), and NOTES_LISTEN, a socket path to bind, only when systemd doesn't pass a socket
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
            "archive_list", "find_recipe", "add_recipe_to_list")
LIST_ONLY = set()  # callers that may use the list operations and nothing else (NOTES_LIST_CALLERS)
SWEEP_AUTHOR = ("Lists sweep", "sweep@lists.invalid")
MAX_ITEM = 200
MAX_ITEMS = 25
MAX_LIST_NAME = 60
LIST_ITEM = re.compile(r"^[-*+][ \t]+(?:\[([ xX])\][ \t]+)?(.*?)[ \t]*$")
# The link under a recipe's section on a list (add_recipe_to_list), which marks the section as one.
RECIPE_LINK = re.compile(r"^\[\[[^\[\]\n]+\]\]$")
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
    # What's in a paren at the end is a note on the item ("Thick cut bacon (2 lb)" is thick cut bacon).
    t = re.sub(r"(?<=\S)\s*\([^()]*\)\s*$", "", t)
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
    each with its items. An item is a top-level `- [ ] text`, `- [x] text` or `- text` line. A section is a
    recipe's (recipe: its link) when a link to it comes under the heading before any item: add_recipe_to_list
    puts one there."""
    lines = text.split("\n")
    _, start = frontmatter(text)
    sections = [{"name": None, "line": None, "start": start, "items": [], "recipe": None}]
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
                sections.append({"name": h.group(2).strip(), "line": i, "start": i + 1, "items": [], "recipe": None})
            continue
        m = LIST_ITEM.match(line)
        if m and m.group(2):
            sections[-1]["items"].append({"line": i, "text": m.group(2), "done": (m.group(1) or " ") != " "})
        elif sections[-1]["name"] and not sections[-1]["items"] and not sections[-1]["recipe"] \
                and RECIPE_LINK.match(line.strip()):
            sections[-1]["recipe"] = line.strip()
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


def emptied_recipe_sections(lines):
    """Takes off the sections add_recipe_to_list made (a heading, and the link to the recipe under it) once
    nothing else is in them: their last item was ticked, swept or moved off. Its names, last first."""
    _, sections = list_parts("\n".join(lines))
    gone = []
    for s in reversed(sections):
        if not s["name"] or s["items"]:
            continue
        body = [line.strip() for line in lines[s["start"]:s["end"]] if line.strip()]
        if len(body) == 1 and RECIPE_LINK.match(body[0]):
            cut(lines, s["line"], s["end"])
            gone.append(s["name"])
    return gone


def write_list(p, lines):
    if in_lists(p):
        emptied_recipe_sections(lines)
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
        under = find_section(sections, parts[-1], recipes=True) if len(parts) > 1 and parts[-1].strip() else None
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
        target = find_section(sections, section, recipes=True) if section else None
        if section and not target:
            return False
        return any(find(sections, x, target) for x in tries)

    found = lists_where(holds)
    if not found and len(spoken) == 1 and not section:
        # "take Theo off", or "take the chowder off": the list with their section, or the recipe's.
        found = lists_where(lambda sections: find_section(sections, spoken[0], recipes=True) is not None)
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


def find_section(sections, name, recipes=False):
    """The section name means. With recipes, a recipe's section is found by part of its name too ("the chowder"
    for Clam Chowder), when it's the only one like it; a person's has to be named in full."""
    want = words(name)
    exact = next((s for s in sections if s["name"] and same(want, words(s["name"]))), None)
    if exact or not recipes:
        return exact
    near = [s for s in sections if s["recipe"] and overlaps(want, words(s["name"]))]
    return near[0] if len(near) == 1 else None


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


def amount_of(text):
    """The amount in an item's paren at the end ("Onion (2 large)" is "2 large"), or "" when there's none, or
    what's in it isn't an amount (Toppings (lettuce, sour cream))."""
    m = re.search(r"\(([^()]*)\)\s*$", text)
    return m.group(1).strip() if m and parse_amount(m.group(1).strip()) else ""


def plain_item(text):
    """An item without its amount, as it's said: "Onion (2 large)" is Onion."""
    return re.sub(r"\s*\([^()]*\)\s*$", "", text) or text


def several_said(found):
    """An item that's on a list more than once, once for each recipe: how many times, each amount with what it's
    for, and what they come to when they add up. "twice: 1 for Chili and 2 large for Clam Chowder, 3 in all"."""
    amounts = [amount_of(i["text"]) for _, i in found]
    parts = [(spoken_amount(a) if a else "one with no amount") + (f" for {s['name']}" if s["name"] else "")
             for (s, _), a in zip(found, amounts)]
    times = {2: "twice", 3: "three times"}.get(len(found), f"{len(found)} times")
    total = add_amounts(amounts) if all(amounts) else None
    return f"{times}: {spoken_join(parts)}" + (f", {spoken_amount(total)} in all" if total else "")


def find_everywhere(item):
    """Whether an item is on any list, for a question that names none."""
    spoken = " ".join(text_arg(item, "item", 1000).split())
    places, found, hits = [], None, []
    for p, m in all_lists().items():
        _, sections = list_parts(read_text(p))
        open_sections = [{**s, "items": [i for i in s["items"] if not i["done"]]} for s in sections]
        here = locate(open_sections, spoken)
        hits += [(m["title"], here)] if here else []
        for s, i in here:
            found = found or redact(i["text"])[0]
            places.append({"list": m["title"], "section": s["name"]})
    if not places:
        return {"list": None, "found": None, "places": [], "message": f"No, {spoken} isn't on any of your lists."}
    if len(hits) == 1 and len(hits[0][1]) > 1:
        # "how many onions do I need": on one list, once for each recipe.
        name = plain_item(found)
        return {"list": places[0]["list"], "found": name, "places": places,
                "message": f"Yes, {name} is on {list_phrase(hits[0][0])} {several_said(hits[0][1])}."}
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
        if len(found) > 1:
            name = plain_item(redact(found[0][1]["text"])[0])
            out.update(found=name, places=[{"section": s["name"], "item": redact(i["text"])[0]} for s, i in found],
                       message=f"Yes, {name} is on {list_phrase(title)} {several_said(found)}.")
        elif found:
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
    if flat and name and not find_section(sections, name, recipes=bool(section)):
        # A list without sections makes none, but one it has (a recipe's) can be named.
        text, name = f"{text} for {name}", ""
    elif not name and not flat and (has_sections or not has_items):
        # "necklace for Sam": a section, on a list that has them or is empty.
        parts = re.split(r"\s+for\s+", text, flags=re.I)
        if len(parts) > 1 and parts[-1].strip():
            text, name = clean_item(" for ".join(parts[:-1])), clean_section(parts[-1])
    target = find_section(sections, name, recipes=bool(section)) if name else None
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
    target = find_section(sections, target_name, recipes=True) if target_name else None
    found = locate(sections, spoken, target)
    if not found:
        near = guesses(sections, spoken, target)
        if near:
            return {"status": "maybe", "item": spoken, "section": None, "ask": did_you_mean(near),
                    "maybe": [redact(i["text"])[0] for _, i in near]}
        return {"status": "missing", "item": spoken, "section": None}
    if in_several(found):
        if not all(s["name"] is None or s["recipe"] for s, _ in found):
            return {"status": "which", "item": spoken, "section": None, "ask": which_one(found)}
        # Onions for the chili and for the chowder: buying them is buying all of them.
        for _, i in sorted(found, key=lambda f: -f[1]["line"]):
            remove_item(lines, i["line"])
        return {"status": "removed", "item": found[0][1]["text"], "section": None,
                "gone": [(i["text"], s["name"]) for s, i in found]}
    s, i = found[0]
    remove_item(lines, i["line"])
    return {"status": "removed", "item": i["text"], "section": s["name"], "gone": [(i["text"], s["name"])]}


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
        if not find_section(sections, name, recipes=True):
            return {"list": title, "path": p, "status": "missing", "items": [],
                    "message": f"{sentence(list_phrase(title))} has no {section} section."}
    done = [tick_one(lines, spoken, name) for spoken in wanted]
    if len(wanted) == 1 and done[0]["status"] in ("missing", "maybe") and not name and find_section(sections, wanted[0], recipes=True):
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
    gone = [g for d in done if d["status"] == "removed" for g in d["gone"]]
    # Only items like it: ask about the first, last, and count the others as not there.
    maybe = [d for d in done if d["status"] == "maybe"]
    missing = [d["item"] for d in done if d["status"] == "missing" or any(d is m for m in maybe[1:])]
    phrase = list_phrase(title)
    out = []
    if removed:
        said = f"{'Took' if dropped else 'Ticked'} {spoken_join(plain_item(redact(t)[0]) for t, _ in removed)} off {phrase}"
        several = [d["gone"] for d in done if d["status"] == "removed" and len(d["gone"]) > 1]
        if len(removed) == 1 and several:
            places = [s for _, s in several[0]]
            said += (f", for {spoken_join(places)}" if all(places) else
                     ", both of them" if len(places) == 2 else f", all {len(places)} of them")
        out.append(said + ".")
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
        texts = [t for t, _ in gone]
        verb = "Drop" if dropped else "Tick"
        subject = message or (f"{verb} {spoken_join(texts)} off {title}" if len(texts) <= 3 else
                              f"{verb} {len(texts)} items off {title}")
        result["commit"] = save_list(agent, p, lines, subject, list_trailers(
            title, via, "tick_off_list", agent, **{"Dropped" if dropped else "Removed": texts}))
    return result


def drop_section(agent, via, list, section, with_items, message):
    """Takes a section off a list. One with items still on it goes only with with_items: otherwise the answer is
    a question. A recipe's goes with its items without asking, since they come from the recipe; the answer
    counts them rather than reading them out."""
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
    s = find_section(sections, name, recipes=True)
    if not s:
        return {"list": title, "path": p, "status": "missing", "items": [],
                "message": f"{sentence(phrase)} has no {name} section."}
    still = [redact(i["text"])[0] for i in s["items"] if not i["done"]]
    if still and not with_items and not s["recipe"]:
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
            "message": f"Took {s['name']} off {phrase}" + (
                "" if not still else
                f", with {'the one thing' if len(still) == 1 else f'the {len(still)} things'} for it" if s["recipe"] else
                f", with {spoken_join(still)}") + "."}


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
    target = find_section(dst_sections, name, recipes=True) if name else None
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
            out += [{**r, "book": m["title"]} for r in book_recipes(p, lines, start)]
        else:
            out.append({"title": m["title"], "path": p, "ingredients": recipe_block(lines, start, len(lines)),
                        "book": None})
    return out


def recipe_matches(raw):
    """(score, recipe) for each recipe whose title is like raw, best first: 3 the same, 2 one in the other, 1 a
    word shared. Refused when raw names nothing but filler ("the recipe")."""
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
    return found


def find_recipe(agent, query="", via=""):
    list_via(agent, via)
    raw = " ".join(text_arg(query, "query", 300).split())
    found = recipe_matches(raw)
    shown = []
    for score, r in found[:3]:
        rec = load_recipe(r)
        shown.append({"title": r["title"], "path": r["path"], "match": ("exact", "close", "related")[3 - score],
                      "ingredients": [redact(x)[0] for x in r["ingredients"]],
                      "servings": rec["servings"],
                      "amounts": [{"name": redact(i["name"])[0], "amount": redact(i["amount"])[0]}
                                  for i in rec["ingredients"]],
                      "trying": [redact(c["text"])[0] for c in open_tries(rec)]})
    if shown:
        message = f"Found {spoken_join(dish(r['title']) for r in shown)} in your recipes."
    else:
        message = f"There's no recipe for {raw} in your notes."
    return {"query": raw, "recipes": shown, "message": message}


# A recipe's own note is written the way the vault's Cooking note says:
#
#   servings: 4                    in the front matter: what it makes
#   ## Ingredients                 `- name - amount`, `- name (amount)` or `- 1 lb cod`
#   ## Prep                        the bowls: a name, with what goes in it indented under it
#   ## Steps                       numbered or bulleted
#   ## Changes                     `- try <date>: ...`, then `kept` or `dropped` once it's been cooked
#
# A change is only ever a try. note_recipe_change writes one; once Justin has
# cooked it, settle_recipe_change marks it kept (putting an amount or an
# addition into Ingredients) or dropped. The recipe itself changes no other
# way here, so what isn't tried yet never reaches a print made clean, or his
# site. Shopping and his own prints use the recipe with its open tries in.
# These write only to a note tagged recipe, and only to its Ingredients lines
# and Changes section; a recipe in a recipe book is read, never written.

SECTION_WORDS = {"ingredients": {"ingredient", "ingredients"}, "prep": {"prep", "preparation", "mise"},
                 "steps": {"step", "steps", "cook", "cooking", "method", "directions", "instructions"},
                 "changes": {"change", "changes", "tweaks"}, "notes": {"note", "notes"}}
VULGAR = {"½": 1 / 2, "⅓": 1 / 3, "⅔": 2 / 3, "¼": 1 / 4, "¾": 3 / 4, "⅛": 1 / 8, "⅜": 3 / 8, "⅝": 5 / 8,
          "⅞": 7 / 8, "⅕": 1 / 5, "⅖": 2 / 5, "⅗": 3 / 5, "⅘": 4 / 5, "⅙": 1 / 6, "⅚": 5 / 6}
_V = "".join(VULGAR)
NUM = rf"(?:\d+\s+\d+/\d+|\d+\s*[{_V}]|\d+/\d+|\d*\.\d+|\d+|[{_V}])"
QTY = re.compile(rf"\s*({NUM})(?:\s*(?:-|–|—|to)\s*({NUM}))?")
# word -> (canonical, kind). Kinds round differently when scaled.
UNIT_FORMS = [("tsp", "tsps", "tsp", "volume"), ("teaspoon", "teaspoons", "tsp", "volume"),
              ("tbsp", "tbsps", "tbsp", "volume"), ("tbs", "tbs", "tbsp", "volume"), ("tbl", "tbl", "tbsp", "volume"),
              ("tablespoon", "tablespoons", "tbsp", "volume"), ("cup", "cups", "cup", "volume"),
              ("ml", "ml", "ml", "metric"), ("l", "l", "l", "metric"), ("liter", "liters", "l", "metric"),
              ("litre", "litres", "l", "metric"), ("pint", "pints", "pint", "volume"),
              ("quart", "quarts", "quart", "volume"), ("qt", "qt", "quart", "volume"),
              ("gallon", "gallons", "gallon", "volume"),
              ("lb", "lbs", "lb", "weight"), ("pound", "pounds", "lb", "weight"), ("oz", "oz", "oz", "weight"),
              ("ounce", "ounces", "oz", "weight"), ("g", "g", "g", "metric"), ("gram", "grams", "g", "metric"),
              ("kg", "kg", "kg", "weight"), ("kilogram", "kilograms", "kg", "weight")] + \
             [(s, p, s, "count") for s, p in (
                 ("can", "cans"), ("jar", "jars"), ("clove", "cloves"), ("spoonful", "spoonfuls"),
                 ("pinch", "pinches"), ("dash", "dashes"), ("bunch", "bunches"), ("package", "packages"),
                 ("pkg", "pkgs"), ("packet", "packets"), ("slice", "slices"), ("stick", "sticks"),
                 ("head", "heads"), ("sprig", "sprigs"), ("handful", "handfuls"), ("bag", "bags"), ("box", "boxes"),
                 ("bottle", "bottles"), ("piece", "pieces"), ("stalk", "stalks"), ("block", "blocks"),
                 ("splash", "splashes"))]
ABBREVIATIONS = {"tsp", "tsps", "tbsp", "tbsps", "tbs", "tbl", "ml", "l", "qt", "oz", "g", "kg", "lb", "lbs", "pkg",
                 "pkgs"}
UNITS = {}
for _s, _p, _c, _k in UNIT_FORMS:
    UNITS.setdefault(_s, (_c, _k, _s, _p))
    UNITS.setdefault(_p, (_c, _k, _s, _p))
SPOKEN_UNITS = {"tsp": ("teaspoon", "teaspoons"), "tbsp": ("tablespoon", "tablespoons"), "lb": ("pound", "pounds"),
                "oz": ("ounce", "ounces"), "g": ("gram", "grams"), "kg": ("kilogram", "kilograms"),
                "ml": ("milliliter", "milliliters"), "l": ("liter", "liters"), "quart": ("quart", "quarts")}
SPOKEN_FRACTIONS = {"½": "a half", "⅓": "a third", "⅔": "two thirds", "¼": "a quarter", "¾": "three quarters",
                    "⅛": "an eighth", "⅜": "three eighths", "⅝": "five eighths", "⅞": "seven eighths"}
EIGHTHS = [0, 1 / 8, 1 / 4, 1 / 3, 3 / 8, 1 / 2, 5 / 8, 2 / 3, 3 / 4, 7 / 8, 1]
# Said instead of an amount, in a paren: "salt (to taste)".
AMOUNT_WORDS = {"to", "a", "an", "some", "pinch", "dash", "handful", "splash", "lots"}
# What a recipe's ingredients are added to a list without (the answer says which were left off).
STAPLES = ["salt", "pepper", "black pepper", "salt and pepper", "kosher salt", "sea salt", "water", "ice", "oil",
           "olive oil", "vegetable oil", "canola oil", "neutral oil", "cooking oil", "cooking spray"]
SCALE_WORDS = {"double": 2, "doubled": 2, "twice": 2, "triple": 3, "tripled": 3, "half": 0.5, "halved": 0.5,
               "halve": 0.5, "quadruple": 4}
ALL_WORDS = {"all", "both", "everything", "all of them", "every one", "them all"}
CHANGE_LINE = re.compile(r"^(try|kept|dropped)\s+(\d{4}-\d{2}-\d{2})\s*:\s*(.*)$", re.I)
ITEM_PREFIX = re.compile(r"^([-*+]|\d+[.)])[ \t]+(?:\[[ xX]\][ \t]+)?")
RECIPE_OPS = ("note_recipe_change", "settle_recipe_change", "print_recipe")
PRINT_SOCKET = os.environ.get("NOTES_PRINT_SOCKET", "")
PRINTS_PER_HOUR = int(os.environ.get("PRINTS_PER_HOUR", "20"))
PRINTS = collections.deque()
MAX_CHANGE = 300


def number(text):
    """The value of a number as written in a recipe (2, 1.5, 1/2, 1 1/2, 1½, ½), or None."""
    s = " ".join(str(text).split())
    if m := re.fullmatch(r"(\d+) (\d+)/(\d+)", s):
        return int(m.group(1)) + int(m.group(2)) / int(m.group(3)) if int(m.group(3)) else None
    if m := re.fullmatch(rf"(\d+) ?([{_V}])", s):
        return int(m.group(1)) + VULGAR[m.group(2)]
    if m := re.fullmatch(r"(\d+)/(\d+)", s):
        return int(m.group(1)) / int(m.group(2)) if int(m.group(2)) else None
    if s in VULGAR:
        return VULGAR[s]
    try:
        return float(s)
    except ValueError:
        return None


def parse_amount(text):
    """An amount that starts with a number, as {lo, hi, unit (as written), canonical, kind, rest, end}: end is
    where its number and unit stop in text. None when it doesn't start with one ("to taste")."""
    m = QTY.match(text)
    if not m or number(m.group(1)) is None:
        return None
    lo, hi = number(m.group(1)), number(m.group(2)) if m.group(2) else None
    end = m.end()
    unit = canonical = ""
    kind = "count"
    u = re.match(r"\s*([A-Za-z]+)\.?(?![A-Za-z])", text[end:])
    if u and u.group(1).lower() in UNITS:
        unit = u.group(1)
        canonical, kind = UNITS[unit.lower()][:2]
        end += u.end()
    return {"lo": lo, "hi": hi, "unit": unit, "canonical": canonical, "kind": kind,
            "rest": text[end:].strip(), "end": end}


def fraction(q, kind):
    """A quantity written for a cook: eighths and thirds for spoons and cups, halves for counts, one decimal for
    weights and whole grams."""
    if kind == "metric":
        return f"{q:.1f}".rstrip("0").rstrip(".") if q < 10 else str(round(q))
    if kind == "weight":
        return f"{q:.1f}".rstrip("0").rstrip(".") if q < 100 else str(round(q))
    whole = int(q)
    part = q - whole
    if kind == "count":
        part = int(part * 2 + 0.5) / 2
        if whole == 0 and part == 0:
            part = 0.5
    else:
        part = min(EIGHTHS, key=lambda e: abs(e - part))
        if whole == 0 and part == 0:
            part = 1 / 8
    if part == 1:
        whole, part = whole + 1, 0
    glyph = next((g for g, v in VULGAR.items() if abs(v - part) < 1e-9), "") if part else ""
    return (str(whole) if whole else "") + glyph if (whole or glyph) else "0"


def unit_for(a, qty):
    """The unit word for qty: as it was written, singular or plural to fit (an abbreviation as it was)."""
    if not a["unit"]:
        return ""
    _, _, singular, plural = UNITS[a["unit"].lower()]
    if singular == plural or a["unit"].lower() in ABBREVIATIONS:
        return a["unit"]
    word = plural if qty > 1 else singular
    return word.capitalize() if a["unit"][:1].isupper() else word


def scale_amount(text, factor):
    """An amount times factor, for a cook to read: "2 tbsp" times 1.5 is "3 tbsp", 3 tsp becomes 1 tbsp and 4
    tbsp ¼ cup. An amount without a number ("to taste") stays as it is, and so does any amount at factor 1."""
    a = parse_amount(text) if text else None
    if not a or abs(factor - 1) < 1e-9:
        return text
    lo, hi = a["lo"] * factor, (a["hi"] * factor if a["hi"] is not None else None)
    canonical, unit = a["canonical"], None
    if canonical == "tsp" and hi is None and lo >= 3 and abs(lo / 1.5 - round(lo / 1.5)) < 1e-6:
        lo, canonical, unit = lo / 3, "tbsp", "tbsp"
    if canonical == "tbsp" and hi is None and lo >= 4 and abs(lo / 4 - round(lo / 4)) < 1e-6:
        lo, unit = lo / 16, ("cups" if lo / 16 > 1 else "cup")
    qty = fraction(lo, a["kind"]) + (f"-{fraction(hi, a['kind'])}" if hi is not None else "")
    word = unit or unit_for(a, hi if hi is not None else lo)
    out = qty + ("" if not word else " " + word)
    rest = a["rest"]
    # "4+" and "1 can, drained" keep their punctuation against the number.
    return out + rest if rest[:1] in ("+", ",", ";", ")") else " ".join(x for x in (out, rest) if x)


# The units add_amounts can put together: each one's family, and how many of the family's smallest it is.
UNIT_SIZES = {"tsp": ("us volume", 1), "tbsp": ("us volume", 3), "cup": ("us volume", 48), "pint": ("us volume", 96),
              "quart": ("us volume", 192), "gallon": ("us volume", 768), "ml": ("metric volume", 1),
              "l": ("metric volume", 1000), "oz": ("us weight", 1), "lb": ("us weight", 16),
              "g": ("metric weight", 1), "kg": ("metric weight", 1000)}


def add_amounts(amounts):
    """What amounts come to, written for a cook: "½ cup" and "3 tbsp" are "11 tbsp", "1" and "2 large" are "3",
    "1 lb" and "8 oz" are "1.5 lb". It's in the biggest of their units that comes out even. None when they don't
    add up: one without a number, a range, or units of different kinds (cloves and tablespoons, grams and
    pounds)."""
    parsed = [parse_amount(a) if a else None for a in amounts]
    if not parsed or any(a is None or a["hi"] is not None for a in parsed):
        return None
    units = {a["canonical"] for a in parsed}
    if not units & UNIT_SIZES.keys():
        if len(units) != 1:
            return None
        unit = units.pop()
        q = sum(a["lo"] for a in parsed)
        word = "" if not unit else UNITS[unit][2] if q <= 1 else UNITS[unit][3]
        return " ".join(x for x in (fraction(q, "count"), word) if x)
    if not units <= UNIT_SIZES.keys() or len({UNIT_SIZES[u][0] for u in units}) != 1:
        return None
    base = sum(a["lo"] * UNIT_SIZES[a["canonical"]][1] for a in parsed)
    # As scale_amount does: teaspoons that make a tablespoon or more, in half tablespoons, are tablespoons, and
    # tablespoons in quarter cups are cups.
    steps = {"tbsp": (1, 2), "cup": (0.25, 4)}
    rolled = steps.keys() - units if UNIT_SIZES[next(iter(units))][0] == "us volume" else set()
    for unit in sorted(units | rolled, key=lambda u: -UNIT_SIZES[u][1]):
        q = base / UNIT_SIZES[unit][1]
        if unit in rolled and (q < steps[unit][0] or abs(q * steps[unit][1] - round(q * steps[unit][1])) > 1e-6):
            continue
        written = fraction(q, UNITS[unit][1])
        if abs((number(written) or 0) - q) < 1e-6:
            break
    word = unit if unit in ABBREVIATIONS else UNITS[unit][2] if q <= 1 else UNITS[unit][3]
    return f"{written} {word}"


def spoken_amount(text):
    """An amount as it's said: "1½ tbsp" is "1 and a half tablespoons"."""
    a = parse_amount(text) if text else None
    if not a:
        return text
    qty = text[:QTY.match(text).end()].strip()
    big = (a["hi"] if a["hi"] is not None else a["lo"]) > 1
    word = a["unit"]
    if a["canonical"] in SPOKEN_UNITS and a["unit"].lower() in (a["canonical"], a["canonical"] + "s", "tbs", "tbl", "qt"):
        word = SPOKEN_UNITS[a["canonical"]][1 if big else 0]

    def said(q):
        q = q.strip()
        m = re.fullmatch(rf"(\d*)\s*([{_V}])", q)
        if m and m.group(2) in SPOKEN_FRACTIONS:
            return f"{m.group(1)} and {SPOKEN_FRACTIONS[m.group(2)]}" if m.group(1) else SPOKEN_FRACTIONS[m.group(2)]
        m = re.fullmatch(r"(?:(\d+) )?(\d+)/(\d+)", q)
        if m:
            glyph = next((g for g, v in VULGAR.items() if abs(v - int(m.group(2)) / int(m.group(3))) < 1e-9), None)
            if glyph in SPOKEN_FRACTIONS:
                return f"{m.group(1)} and {SPOKEN_FRACTIONS[glyph]}" if m.group(1) else SPOKEN_FRACTIONS[glyph]
        return q
    parts = re.split(r"\s*(?:-|–|—|\bto\b)\s*", qty) if a["hi"] is not None else [qty]
    out = " to ".join(said(p) for p in parts)
    if a["hi"] is None and a["lo"] < 1 and word and re.match(r"(?:a|an|two|three|five|seven) ", out):
        out = "half a" if out == "a half" else f"{out} of a"
    return " ".join(x for x in (out, word, a["rest"]) if x)


def section_of(text):
    """Which of a recipe's sections a heading starts, or None."""
    first = re.findall(r"[a-z]+", text.lower())[:1]
    return next((k for k, ws in SECTION_WORDS.items() if first and first[0] in ws), None)


def ingredient_of(text):
    """{name, amount, style, sep} of an ingredient as written: "onion - 2 large", "onion (2 large)", "2 cans
    beans", or just "salt"."""
    text = " ".join(text.split())
    for sep in (" - ", " – ", " — "):
        if sep in text:
            name, amount = (x.strip() for x in text.split(sep, 1))
            if not (parse_amount(name) and not parse_amount(amount)):
                return {"name": name, "amount": amount, "style": "dash", "sep": sep}
    m = re.fullmatch(r"(.+?)\s*\(([^()]*)\)", text)
    if m and (parse_amount(m.group(2)) or (m.group(2).split() or [""])[0].lower() in AMOUNT_WORDS):
        return {"name": m.group(1).strip(), "amount": m.group(2).strip(), "style": "paren", "sep": ""}
    a = parse_amount(text)
    if a and a["rest"]:
        return {"name": a["rest"], "amount": text[:a["end"]].strip(), "style": "first", "sep": ""}
    return {"name": text, "amount": "", "style": "dash", "sep": " - "}


def ingredient_text(i):
    """An ingredient written back in its own style."""
    if not i["amount"]:
        return i["name"]
    if i["style"] == "paren":
        return f"{i['name']} ({i['amount']})"
    if i["style"] == "first":
        return f"{i['amount']} {i['name']}"
    return f"{i['name']}{i.get('sep') or ' - '}{i['amount']}"


def split_why(text):
    """("3 tbsp", "Needs more basil.") from "3 tbsp. Needs more basil.": what's written, and the reason after it."""
    m = re.match(r"^(.*?)(?:[.;](?:\s+(.*))?)?$", text.strip(), re.S)
    return m.group(1).strip(), (m.group(2) or "").strip()


def change_of(status, date, text, line=None):
    """A Changes line, parsed: an amount (ingredient old → new), an addition (add name - amount) or text."""
    out = {"status": status, "date": date, "text": text, "line": line, "kind": "text", "ingredient": "",
           "old": "", "new": "", "why": ""}
    arrow = re.search(r"\s*(?:→|->)\s*", text)
    if arrow:
        m = re.match(rf"^(.*?\S)\s+({NUM}.*)$", text[:arrow.start()])
        new, why = split_why(text[arrow.end():])
        if m and parse_amount(new):
            return {**out, "kind": "amount", "ingredient": m.group(1), "old": m.group(2).strip(), "new": new,
                    "why": why}
    m = re.match(r"^add\s+(.+)$", text, re.I)
    if m:
        name, _, rest = m.group(1).partition(" - ")
        name, why = (name, "") if rest else split_why(name)
        new, why2 = split_why(rest) if rest else ("", "")
        return {**out, "kind": "add", "ingredient": name.strip(), "new": new, "why": why or why2}
    return out


def recipe_sections(lines, start):
    """name -> (first line, end) for each of a recipe's sections, from its headings (## Ingredients). A heading
    under one (### Sauce) is part of it."""
    out, fenced, current = {}, False, None
    for i in range(start, len(lines)):
        if FENCE.match(lines[i]):
            fenced = not fenced
            continue
        h = None if fenced else HEADING.match(lines[i])
        if not h:
            continue
        level = len(h.group(1))
        if current and level <= current[1]:
            out[current[0]] = (out[current[0]][0], i)
            current = None
        if current is None:
            name = section_of(h.group(2))
            if name and name not in out:
                out[name] = (i + 1, len(lines))
                current = (name, level)
    return out


def top_items(lines, begin, end):
    """The top-level list items between begin and end, as (line, text, [the indented items under it])."""
    out = []
    for i in range(begin, end):
        line = lines[i]
        if not line.strip() or HEADING.match(line):
            continue
        m = ITEM_PREFIX.match(line.lstrip())
        if not line[:1].isspace():
            if m:
                out.append((i, line[m.end():].strip(), []))
            else:
                out.append((i, line.strip(), None))
        elif out and m and out[-1][2] is not None:
            out[-1][2].append(line.lstrip()[m.end():].strip())
    return out


def servings_of(fields):
    for key in ("servings", "serves", "yield"):
        m = re.search(r"\d+(?:\.\d+)?", str(fields.get(key, "")))
        if m and float(m.group()) > 0:
            return float(m.group()) if "." in m.group() else int(m.group())
    return None


def parse_recipe(text):
    """A recipe note, parsed: servings, time, ingredients (each with its line), prep groups, steps, changes and
    notes. Ingredients with no Ingredients heading are the note's first list."""
    lines = text.split("\n")
    fields, start = frontmatter(text)
    rec = {"servings": servings_of(fields), "time": str(fields.get("time", "")).strip(), "lines": lines,
           "ingredients": [], "prep": [], "steps": [], "changes": [], "notes": [], "sections": {}}
    parts = recipe_sections(lines, start)
    rec["sections"] = parts
    if "ingredients" in parts:
        group = None
        begin, end = parts["ingredients"]
        for i in range(begin, end):
            h = HEADING.match(lines[i])
            if h:
                group = h.group(2).strip()
                continue
            m = LIST_ITEM.match(lines[i]) if lines[i].strip() and not lines[i][:1].isspace() else None
            if m and m.group(2):
                rec["ingredients"].append({**ingredient_of(m.group(2)), "line": i, "group": group})
    else:
        first = recipe_block(lines, start, len(lines))
        rec["ingredients"] = [{**ingredient_of(t), "line": None, "group": None} for t in first]
    if "prep" in parts:
        for _, text, under in top_items(lines, *parts["prep"]):
            rec["prep"].append({"name": text, "items": under} if under else {"name": None, "items": [text]})
    if "steps" in parts:
        rec["steps"] = [{"text": text, "sub": under or []} for _, text, under in top_items(lines, *parts["steps"])]
    if "changes" in parts:
        for i, text, _ in top_items(lines, *parts["changes"]):
            m = CHANGE_LINE.match(text)
            if m:
                rec["changes"].append(change_of(m.group(1).lower(), m.group(2), m.group(3).strip(), i))
            else:
                rec["changes"].append({**change_of("note", "", text, i)})
    if "notes" in parts:
        rec["notes"] = [text for _, text, _ in top_items(lines, *parts["notes"])]
    return rec


def load_recipe(r):
    """A found recipe, parsed: its own note in full, or a recipe book's recipe's ingredients."""
    if r.get("book"):
        return {"servings": None, "time": "", "lines": None, "sections": {}, "prep": [], "steps": [],
                "changes": [], "notes": [],
                "ingredients": [{**ingredient_of(t), "line": None, "group": None} for t in r["ingredients"]]}
    return parse_recipe(INDEX.meta(r["path"])["text"])


def open_tries(rec):
    return [c for c in rec["changes"] if c["status"] == "try"]


def match_ingredients(ingredients, spoken):
    """The ingredients spoken names: the same name, else the ones whose names it's part of (basil for jarred thai
    basil)."""
    want = words(spoken)
    exact = [i for i in ingredients if same(want, words(i["name"]))]
    return exact or [i for i in ingredients if overlaps(want, words(i["name"]))]


def with_tries(rec):
    """The ingredients with the open tries in (an amount marked with was, an addition with added), and the
    tries."""
    ingredients = [dict(i) for i in rec["ingredients"]]
    for c in open_tries(rec):
        if c["kind"] == "amount":
            hits = match_ingredients(ingredients, c["ingredient"])
            if len(hits) == 1:
                hits[0]["was"] = hits[0]["amount"]
                hits[0]["amount"] = c["new"]
        elif c["kind"] == "add":
            # After the last of the main ingredients, the ones under no subheading, as a kept one would go.
            at = max((n + 1 for n, i in enumerate(ingredients) if i["group"] is None), default=len(ingredients))
            ingredients.insert(at, {"name": c["ingredient"], "amount": c["new"], "style": "dash", "sep": " - ",
                                    "line": None, "group": None, "added": True})
    return ingredients


def recipe_named(name, write=False):
    """The one recipe name means; Refused with a question when it's several, and when there's none. To change
    one (write), it has to be a note of its own."""
    raw = " ".join(text_arg(name, "recipe", 300).split())
    found = recipe_matches(raw)
    if not found:
        raise Refused(f"There's no recipe for {raw} in your notes.")
    best = [r for score, r in found if score == found[0][0]]
    if len(best) > 1:
        raise Refused(f"Which recipe: {spoken_or(dish(r['title']) for r in best[:4])}?")
    r = best[0]
    if write and r["book"]:
        raise Refused(f"{dish(r['title'])} is in {r['book']}. It needs a note of its own before I can change it.")
    return r


def scale_arg(rec, title, servings, scale):
    """(factor, how it's said, a note to add) for servings or scale, either one given or neither. A recipe that
    doesn't say what it makes can be doubled but not made for six; then it's as written, and the note says so."""
    servings = str(servings if servings is not None else "").strip()
    scale = str(scale if scale is not None else "").strip().lower()
    if servings and scale:
        raise Refused("give servings or scale, not both")
    if scale:
        factor = SCALE_WORDS.get(scale)
        if factor is None:
            factor = number(scale.rstrip("x").strip())
        if factor is None or not 0.1 <= factor <= 20:
            raise Refused("scale is how many times the recipe, like 2 or 0.5")
        said = {2: "doubled", 3: "tripled", 0.5: "halved"}.get(factor, f"times {fraction(factor, 'count')}")
        return factor, said, ""
    if servings:
        n = number(servings)
        if n is None or not 0 < n <= 100:
            raise Refused("servings is how many it should make, like 6")
        n = int(n) if n == int(n) else n
        if not rec["servings"]:
            return 1, "", f" {title} doesn't say how many it serves, so it's as written."
        if n == rec["servings"]:
            return 1, f"for {n}", ""
        return n / rec["servings"], f"for {n}", ""
    return 1, "", ""


def try_label(c):
    """What a try is about, said: "the thai basil", or its first few words."""
    if c["kind"] in ("amount", "add") and c["ingredient"]:
        return f"the {c['ingredient'].lower()}"
    text = c["text"].rstrip(".")
    text = text[:1].lower() + text[1:] if text[1:2].islower() else text
    return text if len(text) <= 40 else text[:40].rsplit(" ", 1)[0] + "..."


def try_said(c):
    """A try as it's said back: "thai basil, 3 tablespoons instead of 2"."""
    if c["kind"] == "amount":
        old, new = parse_amount(c["old"]), parse_amount(c["new"])
        if old and new and old["unit"].lower() == new["unit"].lower() and old["rest"] == new["rest"]:
            was = spoken_amount(c["old"][:QTY.match(c["old"]).end()].strip())
        else:
            was = spoken_amount(c["old"])
        return f"{c['ingredient']}, {spoken_amount(c['new'])} instead of {was}"
    if c["kind"] == "add":
        return f"add {c['ingredient']}" + (f", {spoken_amount(c['new'])}" if c["new"] else "")
    text = c["text"].rstrip(".")
    return text[:1].lower() + text[1:] if text[1:2].islower() else text


def recipe_trailers(title, via, tool, agent, changes):
    out = [f"Recipe: {title}"] + [f"Change: {redact(c)[0]}" for c in changes] + [f"Via: {via}", f"Tool: {tool}"]
    if agent not in LIST_ONLY:
        out.append(f"Agent: {agent}")
    return "\n".join(out)


def put_change(lines, rec, line, replace=None):
    """Writes a Changes line: in place of the line at replace, else at the end of Changes, which is made at the
    end of the note when there's none."""
    if replace is not None:
        lines[replace] = line
        return
    if "changes" in rec["sections"]:
        begin, end = rec["sections"]["changes"]
        items = top_items(lines, begin, end)
        if items:
            at = item_end(lines, items[-1][0])
            lines[at:at] = [line]
        else:
            lines[begin:end] = ["", line] + ([""] if end < len(lines) else [])
        return
    while lines and not lines[-1].strip():
        lines.pop()
    lines += ["", "## Changes", "", line]


def amount_arg(value, current):
    """A new amount from what was said: one with a number and unit, a bare number (in the current unit), or more,
    less, double or half of the current one."""
    said = " ".join(str(value).split()).strip()
    word = said.lower().rstrip(".")
    a = parse_amount(current) if current else None
    factor = {"more": 1.5, "a lot more": 2, "less": 0.75, "a lot less": 0.5, "double": 2, "twice": 2,
              "half": 0.5, "halve": 0.5, "triple": 3}.get(word)
    if factor:
        if not a:
            raise Refused(f"How much, exactly? It's {current or 'not measured'} now.")
        return scale_amount(current, factor)
    new = parse_amount(said)
    if not new:
        if said.split()[0].lower() in AMOUNT_WORDS:
            return said
        raise Refused(f"{said!r} isn't an amount; give one like 3 tbsp, or more or less")
    if not new["unit"] and not new["rest"] and a and (a["unit"] or a["rest"]):
        return " ".join(x for x in (said, a["unit"], a["rest"]) if x)
    return said


def more_or_less(rec, change):
    """(ingredient, "more" or "less") when change asks for more or less of one ingredient ("needs more basil
    flavor"), and that ingredient has an amount to change; else None."""
    m = re.search(r"\b(more|less|extra|fewer)\b\s+(?:of\s+)?(?:the\s+)?(.+)", change, re.I)
    if not m:
        return None
    found = []
    for _, w in words(m.group(2))[:4]:
        if w in SMALL_WORDS or w in FILLER:
            continue
        for hit in match_ingredients(rec["ingredients"], w):
            if hit not in found:
                found.append(hit)
    if len(found) != 1 or not parse_amount(found[0]["amount"]):
        return None
    return found[0]["name"], "less" if m.group(1).lower() in ("less", "fewer") else "more"


def note_recipe_change(agent, recipe="", change="", ingredient="", amount="", message="", via=""):
    via = list_via(agent, via)
    r = recipe_named(recipe, write=True)
    change = " ".join(text_arg(change, "change", 1000, empty=True).split())
    ingredient = " ".join(text_arg(ingredient, "ingredient", 200, empty=True).split())
    amount = " ".join(text_arg(str(amount) if isinstance(amount, (int, float)) and not isinstance(amount, bool)
                               else amount, "amount", 100, empty=True).split())
    message = optional_message(message)
    if len(change) > MAX_CHANGE:
        raise Refused(f"change is at most {MAX_CHANGE} characters")
    if not change and not ingredient:
        raise Refused("What should change next time?")
    refuse_secrets(" ".join((change, ingredient, amount)), "change")
    p, title = r["path"], r["title"]
    name = dish(title)
    rec = parse_recipe(read_text(p))
    lines = rec["lines"]
    why = sentence(change.rstrip(".")) + "." if change else ""
    replace = None
    if not ingredient and change and (inferred := more_or_less(rec, change)):
        ingredient, amount = inferred
    elif ingredient and not amount and (said := re.search(r"\b(more|less|extra|fewer)\b", change, re.I)):
        amount = "less" if said.group(1).lower() in ("less", "fewer") else "more"
    if ingredient:
        hits = match_ingredients(rec["ingredients"], ingredient)
        if len(hits) > 1:
            raise Refused(f"Which one: {spoken_or(h['name'] for h in hits)}?")
        if hits:
            hit = hits[0]
            if not amount:
                raise Refused(f"How much {hit['name']} next time? It's {spoken_amount(hit['amount']) or 'not measured'}"
                              " now.")
            new = amount_arg(amount, hit["amount"])
            body = f"{hit['name']} {hit['amount'] or 'none'} → {new}"
            c = change_of("try", "", body)
            if c["kind"] != "amount" or not hit["amount"]:
                c = {**c, "kind": "amount", "ingredient": hit["name"], "old": hit["amount"] or "none", "new": new}
            same_try = [t for t in open_tries(rec) if t["kind"] == "amount"
                        and match_ingredients([hit], t["ingredient"])]
            replace = same_try[-1]["line"] if same_try else None
        else:
            new = amount_arg(amount, "") if amount else ""
            body = f"add {ingredient}" + (f" - {new}" if new else "")
            c = change_of("try", "", body)
            c["ingredient"], c["new"] = ingredient, new
        line = f"- try {datetime.date.today().isoformat()}: {body}" + (f". {why}" if why else "")
    else:
        body = why
        c = change_of("try", "", body)
        line = f"- try {datetime.date.today().isoformat()}: {body}"
    put_change(lines, rec, line, replace)
    count_write(agent)
    said = try_said(c)
    subject = message or f"Try on {title}: {redact(body)[0]}"[:MAX_MESSAGE]
    commit_id = save_list(agent, p, lines, subject, recipe_trailers(
        title, via, "note_recipe_change", agent, [line[2:]]))
    out = {"recipe": title, "path": p, "change": line[2:], "status": "replaced" if replace is not None else "added",
           "message": (f"Changed what's next on {name}: {said}." if replace is not None else
                       f"Next time on {name}: {said}.")}
    if commit_id:
        out["commit"] = commit_id
    return out


def tries_meant(tries, spoken):
    """The open tries spoken is about: all of them, the one whose ingredient or words it names, or the ones it
    could be."""
    if spoken.lower().strip(" .") in ALL_WORDS:
        return tries
    want = [w for w in words(spoken) if w[1] not in SMALL_WORDS and w[1] not in {"change", "try", "one", "the"}]
    if not want:
        return tries
    named = [c for c in tries if c["ingredient"] and overlaps(want, words(c["ingredient"]))]
    if named:
        return named
    scored = [(sum(any(alike(w, h) for h in words(c["text"])) for w in want), c) for c in tries]
    top = max((s for s, _ in scored), default=0)
    return [c for s, c in scored if s and s == top]


def settle_recipe_change(agent, recipe="", verdict="", change="", message="", via=""):
    via = list_via(agent, via)
    r = recipe_named(recipe, write=True)
    verdict = text_arg(verdict, "verdict", 40).strip().lower()
    verdict = {"keep": "kept", "kept": "kept", "worked": "kept", "yes": "kept", "drop": "dropped",
               "dropped": "dropped", "no": "dropped"}.get(verdict)
    if not verdict:
        raise Refused("verdict is kept or dropped")
    change = " ".join(text_arg(change, "change", 300, empty=True).split())
    message = optional_message(message)
    p, title = r["path"], r["title"]
    name = dish(title)
    rec = parse_recipe(read_text(p))
    lines = rec["lines"]
    tries = open_tries(rec)
    if not tries:
        raise Refused(f"There's nothing being tried on {name}.")
    chosen = tries_meant(tries, change) if change else tries
    if not chosen or (len(chosen) > 1 and change.lower().strip(" .") not in ALL_WORDS):
        raise Refused(f"Which change on {name}: {spoken_or(try_label(c) for c in chosen or tries)}?")
    today = datetime.date.today().isoformat()
    said, by_hand, missing, trailers, additions = [], [], [], [], []
    # The Changes lines first, then amounts in place, then additions, which move the lines below them.
    for c in chosen:
        lines[c["line"]] = re.sub(r"\btry\s+\d{4}-\d{2}-\d{2}", f"{verdict} {today}", lines[c["line"]], count=1,
                                  flags=re.I)
        trailers.append(f"{verdict} {c['text']}")
    for c in chosen:
        if verdict == "dropped":
            said.append(try_label(c))
        elif c["kind"] == "amount":
            hits = [i for i in match_ingredients(rec["ingredients"], c["ingredient"]) if i["line"] is not None]
            if len(hits) == 1:
                i = hits[0]
                m = ITEM_PREFIX.match(lines[i["line"]])
                lines[i["line"]] = (lines[i["line"]][:m.end()] if m else "- ") + ingredient_text({**i, "amount": c["new"]})
                said.append(f"{i['name']} is {spoken_amount(c['new'])}")
            else:
                missing.append(c["ingredient"])
        elif c["kind"] == "add":
            additions.append(c)
        else:
            by_hand.append(try_label(c))
    listed = [i for i in rec["ingredients"] if i["line"] is not None]
    style = collections.Counter(i["style"] for i in listed).most_common(1)[0][0] if listed else "dash"
    new_lines = ["- " + ingredient_text({"name": c["ingredient"], "amount": c["new"], "style": style, "sep": " - "})
                 for c in additions]
    if additions and listed:
        main = [i for i in listed if i["group"] is None] or listed
        at = item_end(lines, max(i["line"] for i in main))
        lines[at:at] = new_lines
    elif additions and "ingredients" in rec["sections"]:
        at = rec["sections"]["ingredients"][0]
        lines[at:at] = ["", *new_lines]
    elif additions:
        missing += [c["ingredient"] for c in additions]
        additions = []
    for c in additions:
        said.append(f"{c['ingredient']} is in")
        by_hand.append(c["ingredient"])
    count_write(agent)
    if verdict == "dropped":
        what = "the change" if len(said) == 1 else f"{len(said)} changes"
        text = f"Dropped {what} on {name}: {spoken_join(said)}. The recipe stays as it was."
    else:
        parts = [f"Kept on {name}: {spoken_join(said)}." if said else f"Kept on {name}."]
        if by_hand:
            parts.append(f"The steps need {spoken_join(by_hand)} put in by hand.")
        if missing:
            parts.append(f"I couldn't find {spoken_join(missing)} in the ingredients, so change it there by hand.")
        text = " ".join(parts)
    subject = message or f"{'Keep' if verdict == 'kept' else 'Drop'} {len(chosen)} change(s) on {title}"
    commit_id = save_list(agent, p, lines, subject, recipe_trailers(title, via, "settle_recipe_change", agent,
                                                                     trailers))
    out = {"recipe": title, "path": p, "verdict": verdict, "settled": [c["text"] for c in chosen], "message": text}
    if commit_id:
        out["commit"] = commit_id
    return out


def recipe_card(r, factor=1, clean=False):
    """What a print shows: the recipe scaled, with its open tries in unless clean."""
    rec = load_recipe(r)
    ingredients = rec["ingredients"] if clean else with_tries(rec)
    clean_text = lambda t: redact(t)[0]  # noqa: E731 - nothing hidden is printed either
    servings = rec["servings"]
    shown = None
    if servings:
        made = servings * factor
        shown = int(made) if abs(made - round(made)) < 1e-9 else round(made, 1)
    return {
        "title": clean_text(r["title"]),
        "servings": shown,
        "base_servings": servings,
        "factor": round(factor, 4),
        "time": clean_text(rec["time"]),
        "ingredients": [{"group": clean_text(i["group"]) if i.get("group") else None, "name": clean_text(i["name"]),
                         "amount": clean_text(scale_amount(i["amount"], factor)),
                         "was": clean_text(scale_amount(i["was"], factor)) if i.get("was") else None,
                         "added": bool(i.get("added"))} for i in ingredients],
        "prep": [{"name": clean_text(g["name"]) if g["name"] else None, "items": [clean_text(x) for x in g["items"]]}
                 for g in rec["prep"]],
        "steps": [{"text": clean_text(s["text"]), "sub": [clean_text(x) for x in s["sub"]]} for s in rec["steps"]],
        "trying": [] if clean else [clean_text(c["text"]) for c in open_tries(rec)],
        "notes": [clean_text(n) for n in rec["notes"]],
        "clean": bool(clean),
        "printed": datetime.date.today().isoformat(),
    }


def to_printer(card):
    """Hands a card to the print service; its reply, or Refused."""
    if not PRINT_SOCKET:
        raise Refused("Printing isn't set up on this host yet.")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(DEADLINE)
            s.connect(PRINT_SOCKET)
            s.sendall(json.dumps(card, ensure_ascii=False).encode("utf-8") + b"\n")
            s.shutdown(socket.SHUT_WR)
            data = b""
            while len(data) < 65536:
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        reply = json.loads(data.decode("utf-8"))
    except (OSError, socket.timeout, ValueError) as err:
        print(f"notes: the print service: {type(err).__name__}: {err}", file=sys.stderr)
        raise Refused("I couldn't reach the printer just now.") from None
    if not isinstance(reply, dict) or not reply.get("ok"):
        raise Refused(str((reply or {}).get("error") or "The printer didn't take it.")[:200])
    return reply


def print_recipe(agent, recipe="", servings="", scale="", clean=False, via=""):
    list_via(agent, via)
    r = recipe_named(recipe)
    clean = flag_arg(clean, "clean")
    rec = load_recipe(r)
    factor, how, note = scale_arg(rec, dish(r["title"]), servings, scale)
    now = time.monotonic()
    while PRINTS and now - PRINTS[0] > 3600:
        PRINTS.popleft()
    if len(PRINTS) >= PRINTS_PER_HOUR:
        raise Refused(f"That's {PRINTS_PER_HOUR} prints in the last hour, the most I'll send; try again later.")
    card = recipe_card(r, factor, clean)
    reply = to_printer(card)
    PRINTS.append(now)
    tries = [] if clean else open_tries(rec)
    one = len(tries) == 1
    if tries and all(c["ingredient"] for c in tries):
        with_what = f", with {spoken_join(try_label(c) for c in tries)} {'change' if one else 'changes'}"
    elif tries:
        with_what = f", with {'one change' if one else f'{len(tries)} changes'} to try"
    else:
        with_what = ""
    # "Sent Chowder for 6 to the printer", "Sent Chowder, doubled, to the printer".
    scaled = "" if not how else f" {how}" if how.startswith("for ") else f", {how},"
    return {"recipe": r["title"], "path": r["path"], "factor": card["factor"], "servings": card["servings"],
            "trying": card["trying"], "job": reply.get("job"), "pages": reply.get("pages"),
            "message": f"Sent {dish(r['title'])}{scaled} to the printer{with_what}.{note}"}


def dish(title):
    """A recipe as it's said, and as its section on a list is named: its title without " Recipe" (Enchiladas
    Recipe is Enchiladas)."""
    return re.sub(r"\s+recipe$", "", title, flags=re.I).strip() or title


def recipe_link(r):
    """The wiki-link to a recipe: its note, or its heading in a recipe book."""
    note = posixpath.splitext(posixpath.basename(r["path"]))[0]
    heading = " ".join(re.sub(r"[\[\]|#^]", " ", r["title"]).split())
    return f"[[{note}#{heading}]]" if r["book"] else f"[[{note}]]"


def add_recipe_to_list(agent, recipe="", servings="", scale="", list="", message="", via=""):
    """Puts what a recipe needs on a list, Shopping unless another is named, scaled, under a section named for the
    recipe with a link to it, so it's clear what each item is for. Each recipe has its own line for an onion,
    with its own amount, even when another recipe or Justin has one on the list: a tick takes them all
    (tick_one), and read_list adds them up. Adding the recipe again changes its section's amounts to the new
    scale. The section goes once its last item does (emptied_recipe_sections). The answer names the recipe, not
    its items: a recipe's worth, said aloud, is too long."""
    via = list_via(agent, via)
    r = recipe_named(recipe)
    message = optional_message(message)
    rec = load_recipe(r)
    factor, how, note = scale_arg(rec, dish(r["title"]), servings, scale)
    p = find_list(list) if str(list).strip() else find_list("shopping")
    title = INDEX.meta(p)["title"]
    lines, sections = list_parts(read_text(p))
    name = dish(r["title"])
    target = find_section(sections, name)
    own = target["items"] if target else []
    staples = [words(s) for s in STAPLES]
    left_off, wanted = [], {}
    for i in with_tries(rec):
        item = " ".join(i["name"].split())
        if not item:
            continue
        if any(same(words(item), s) for s in staples):
            left_off.append(item.lower())
            continue
        key = next((k for k in wanted if same(words(item), words(k))), item)
        wanted.setdefault(key, []).append(scale_amount(i["amount"], factor))
    done, new = [], []
    for item, amounts in wanted.items():
        # Garlic in the sauce and in the topping is one line: what they come to, or the first when they don't add up.
        amount = (add_amounts(amounts) if len(amounts) > 1 else None) or amounts[0]
        text = clean_item(f"{item} ({amount})" if amount and parse_amount(amount) else item)
        hit = next((i for i in own if same(words(text), words(i["text"]))), None)
        if not hit:
            new.append(text)
            done.append({"item": text, "status": "added", "section": name})
        elif hit["done"] or hit["text"] != text:
            # Ticked in Obsidian and not swept out yet goes back on; a new scale changes the amount.
            lines[hit["line"]] = re.sub(r"\[[xX]\]", "[ ]", item_prefix(lines[hit["line"]]), count=1) + text
            done.append({"item": text, "status": "back" if hit["done"] else "updated", "section": name,
                         "was": hit["text"]})
        else:
            done.append({"item": text, "status": "already", "section": name})
    made = []
    if new:
        block = [f"- [ ] {t}" for t in new]
        if target:
            insert_item(lines, target, block)
        else:
            add_section(lines, name, [recipe_link(r), "", *block])
            made = [name]
    added = [d["item"] for d in done if d["status"] in ("added", "back")]
    updated = [f"{d['was']} -> {d['item']}" for d in done if d["status"] == "updated"]
    phrase = list_phrase(title)
    scaled = "" if not how else f" {how}" if how.startswith("for ") else f", {how},"
    if not done:
        text = f"Everything {name} needs is a staple, so nothing went on {phrase}."
    elif added:
        text = f"Added the {name} ingredients{scaled} to {phrase}."
    elif updated:
        text = f"Updated the {name} ingredients{scaled} on {phrase}."
    else:
        text = f"Everything for {name}{scaled} is already on {phrase}."
    out = {"recipe": r["title"], "list": title, "path": p, "section": name, "factor": round(factor, 4),
           "left_off": left_off, "items": [{k: d[k] for k in ("item", "status", "section")} for d in done],
           "message": text + note, "status": "added" if added else "updated" if updated else "already"}
    if added or updated:
        count_write(agent)
        subject = message or (f"Add {r['title']}'s ingredients to {title}" if added else
                              f"Update {r['title']}'s ingredients on {title}")
        out["commit"] = save_list(agent, p, lines, subject, list_trailers(
            title, via, "add_recipe_to_list", agent, Recipe=[r["title"]], **{"Added-section": made},
            Added=added, Changed=updated))
    return out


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
        emptied_recipe_sections(lines)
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
                                move_on_list, archive_list, find_recipe, add_recipe_to_list, note_recipe_change,
                                settle_recipe_change, print_recipe)}
LOCK = threading.Lock()


def handle(agent, request):
    if not isinstance(request, dict) or request.get("op") not in OPS:
        raise Refused(f"unknown request; the operations are {', '.join(OPS)}")
    if agent in LIST_ONLY and request["op"] not in LIST_OPS + RECIPE_OPS:
        raise Refused(f"this caller may only use the list and recipe operations ({', '.join(LIST_OPS + RECIPE_OPS)})")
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
