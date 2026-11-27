#!/usr/bin/env python3
"""Tests notes.py and notes-scan.py against a temporary vault and a fake Paperclip.

notes.py's checks are tested in-process. Then the service runs as systemd
would start it, on a socket in a temporary folder, with this test's uid as
the researcher; files written straight into the vault stand in for changes
arriving through Obsidian Sync. notes-scan.py then reads the history it made.

usage: test.py <notes.py> <notes-scan.py> <jev server.py>
"""
import importlib.util
import json
import os
import pathlib
import secrets
import socket
import stat
import string
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SERVICE, SCANNER, JEV = (pathlib.Path(a) for a in sys.argv[1:4])
TMP = pathlib.Path(tempfile.mkdtemp())
VAULT = TMP / "vault"
STATE = TMP / "state"
STATE.mkdir()
os.environ.update(VAULT=str(VAULT), STATE_DIR=str(STATE), NOTES_PATTERNS=str(JEV))
failures = []


def check(what, ok):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def refused(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except notes.Refused as err:
        return str(err)
    return None


def token(prefix, n, alphabet=string.ascii_letters + string.digits):
    return prefix + "".join(secrets.choice(alphabet) for _ in range(n))


spec = importlib.util.spec_from_file_location("notes", SERVICE)
notes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notes)
VAULT.mkdir()

# Paths -----------------------------------------------------------------------
for good in ["inbox/idea.md", "Lab/Hosts/agents.md", "Journal 2026.md", "café/notes.md"]:
    check(f"the path {good!r} is fine", refused(notes.clean_path, good) is None)
for bad in ["../x.md", "/etc/x.md", ".git/config", ".obsidian/x.md", "inbox/.hidden.md", "a.txt", "a/./b.md",
            "a//b.md", "a\\b.md", "a:b.md", "folder. /x.md", "a\x07.md", "x#y.md", ""]:
    check(f"the path {bad!r} is refused", refused(notes.clean_path, bad) is not None)
(VAULT / "outside").symlink_to("/etc")
check("a path through a symlink is refused", "symbolic link" in (refused(notes.clean_path, "outside/passwd.md") or ""))
(VAULT / "outside").unlink()

# Secrets ---------------------------------------------------------------------
ghp = token("ghp_", 36)
samples = {
    "a GitHub token": f"my token is {ghp}",
    "an Anthropic key": "key " + token("sk-ant-api03-", 40),
    "a private key": "-----BEGIN OPENSSH PRIVATE KEY-----",
    "a JSON web token": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
    "a Tailscale key": token("tskey-auth-", 30),
    "a card number": "card 4111 1111 1111 1111 exp 12/29",
    "a social security number": "ssn 123-45-6789",
    "an IBAN": "IBAN GB82 WEST 1234 5698 7654 32",
    "a credential": "password: Tr0ub4dor&3xyz",
}
for kind, text in samples.items():
    check(f"{kind} is refused", refused(notes.refuse_secrets, text, "text") is not None)
for text in ["token: `notes/deploy-key`", "password = <your password here>", "api_key: ${PAPERCLIP_AGENT_KEY}",
             "the token is in 1Password", "card 4111 1111 1111 1112", "at 1700000000000 ms", "port 8443, 2 GB",
             "ssn-like 000-12-3456", "secret: ********"]:
    check(f"{text!r} passes", refused(notes.refuse_secrets, text, "text") is None)
shown, hidden = notes.redact(f"before {ghp} after")
check("redaction hides the token and says so", ghp not in shown and "⟦redacted: a GitHub token⟧" in shown and hidden)
check("text carrying the marker back is refused", "marker" in (refused(notes.refuse_secrets, shown, "content") or ""))

# Parsing ---------------------------------------------------------------------
parsed = notes.parse("Projects/Plan.md", "---\ntags: [lab, todo]\naliases:\n  - Roadmap draft\n---\n"
                     "# Plan\n\nSee [[Home]] and [[Ideas#Later|later]] and [the host](../Lab/agents.md).\n"
                     "#project/big and `#notatag`\n```\n# not a heading [[NotALink]]\n```\n## Later\n")
check("front matter tags and inline tags are read", parsed["tags"] == ["lab", "project/big", "todo"])
check("aliases are read", parsed["aliases"] == ["Roadmap draft"])
check("headings outside code are read", [h["text"] for h in parsed["headings"]] == ["Plan", "Later"])
check("wiki and Markdown links are read, outside code",
      [(l["target"], l["heading"]) for l in parsed["links"]] == [("Home", None), ("Ideas", "Later"), ("../Lab/agents.md", None)])

# The service -------------------------------------------------------------------
(VAULT / "Projects").mkdir()
(VAULT / "Home.md").write_text("# Home\n\nStart at [[Plan]]. #index\n")
(VAULT / "Projects" / "Plan.md").write_text("---\ntags: [lab]\n---\n# Plan\n\nThe lab plan.\n\n## Now\n\n- one\n\n"
                                            "## Later\n\n- two\n")
(VAULT / "Private.md").write_text(f"# Private\n\nold key {ghp}\n")
(VAULT / ".obsidian").mkdir()
(VAULT / ".obsidian" / "app.json").write_text("{}")

SOCK = TMP / "notes.sock"


def start(agents, **extra):
    env = {**os.environ, "NOTES_AGENTS": agents, "NOTES_LISTEN": str(SOCK), "WATCH_SECONDS": "0.5", **extra}
    if SOCK.exists():
        SOCK.unlink()
    proc = subprocess.Popen([sys.executable, "-I", str(SERVICE)], env=env)
    for _ in range(200):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.connect(str(SOCK))
            break
        except OSError:
            time.sleep(0.05)
    return proc


def call(op, **args):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(str(SOCK))
        s.sendall(json.dumps({"op": op, "args": args}).encode() + b"\n")
        s.shutdown(socket.SHUT_WR)
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    return json.loads(data)


def ok(reply):
    return reply.get("result") if reply.get("ok") else None


def git(*args):
    return subprocess.run(["git", "-C", str(VAULT), *args], capture_output=True, text=True).stdout


def wait_for_commit(count):
    for _ in range(100):
        if int(git("rev-list", "--count", "HEAD").strip() or 0) >= count:
            return True
        time.sleep(0.05)
    return False


uid = os.getuid()
proc = start(f"{uid}=researcher")
check("the first start commits what's there as Obsidian Sync",
      git("log", "-1", "--format=%an").strip() == "Obsidian Sync")
check("dot-folders stay out of git", ".obsidian" not in git("ls-files"))

found = ok(call("search_notes", query="plan"))
check("search finds the note by its title first", found and found["results"][0]["path"] == "Projects/Plan.md")
check("search by tag", [r["path"] for r in ok(call("search_notes", tag="index"))["results"]] == ["Home.md"])
check("search in a folder", [r["path"] for r in ok(call("search_notes", query="the", folder="Projects"))["results"]]
      == ["Projects/Plan.md"])
hit = ok(call("search_notes", query="key"))
check("search snippets are redacted", hit and ghp not in json.dumps(hit) and "redacted" in json.dumps(hit))

note = ok(call("read_note", path="Plan"))
check("a note is read by its link target", note and note["path"] == "Projects/Plan.md" and "The lab plan." in note["content"])
check("a read has the revision, headings and tags", note["revision"] and [h["text"] for h in note["headings"]]
      == ["Plan", "Now", "Later"] and note["tags"] == ["lab"])
secret_note = ok(call("read_note", path="Private.md"))
check("a read hides a secret and says so", ghp not in secret_note["content"] and secret_note["redacted"])
check("links out are resolved", ok(call("read_note", path="Home.md"))["links_out"][0]["path"] == "Projects/Plan.md")

listed = ok(call("list_notes"))
check("list shows folders and notes at the top", listed["folders"] == ["Projects"]
      and [n["path"] for n in listed["notes"]] == ["Home.md", "Private.md"])
check("list recursive", len(ok(call("list_notes", recursive=True))["notes"]) == 3)
check("backlinks", [b["path"] for b in ok(call("backlinks", path="Projects/Plan.md"))["backlinks"]] == ["Home.md"])

created = ok(call("create_note", path="inbox/test.md", content="# Test\n\nfirst", message="Add a test note (LAB-1)"))
check("create writes the note", created and (VAULT / "inbox" / "test.md").read_text() == "# Test\n\nfirst\n")
log = git("log", "-1", "--format=%an|%ae|%cn|%s|%b")
check("the commit is the researcher's, with its trailers", log.startswith(
    "Researcher (agent)|hermes-researcher@agents.invalid|notes service|Add a test note (LAB-1)|Agent: researcher\nTool: create_note"))
check("a second create is refused", "already exists" in call("create_note", path="inbox/test.md", content="x",
                                                                message="again").get("error", ""))
check("a path differing only in case is refused", "case" in call("create_note", path="Inbox/other.md", content="x",
                                                                  message="x").get("error", ""))
check("a path outside the vault is refused", not call("create_note", path="../x.md", content="x", message="x")["ok"])
check("no temporary files are left", not list(VAULT.rglob(".notes-*")))

(VAULT / "Home.md").write_text("# Home\n\nStart at [[Plan]]. #index\n\nJustin's line.\n")
appended = ok(call("append_to_note", path="Projects/Plan.md", text="- three", heading="Now", message="Add three"))
plan = (VAULT / "Projects" / "Plan.md").read_text()
check("append under a heading lands at the end of that section", appended and "- one\n\n- three\n\n## Later" in plan)
last_two = git("log", "-2", "--format=%an %s", "--name-only")
check("a change from Sync is committed apart, before the agent's", "Obsidian Sync" in last_two
      and git("show", "--name-only", "--format=", "HEAD").split() == ["Projects/Plan.md"])
check("append to a missing note is refused", not call("append_to_note", path="nope.md", text="x", message="x")["ok"])
check("append with create makes it", ok(call("append_to_note", path="inbox/log.md", text="entry", message="log",
                                             create=True, heading="Log")) is not None
      and (VAULT / "inbox" / "log.md").read_text() == "## Log\n\nentry\n")

twice = call("replace_in_note", path="Projects/Plan.md", old="- t", new="- T", message="x")
check("an ambiguous replace is refused, with the count", "2 times" in twice.get("error", ""))
check("a replace that matches nothing is refused", "doesn't contain" in call(
    "replace_in_note", path="Projects/Plan.md", old="nothing like this", new="x", message="x").get("error", ""))
check("a unique replace works", ok(call("replace_in_note", path="Projects/Plan.md", old="- three", new="- 3",
                                        message="Number it")) and "- 3\n" in (VAULT / "Projects/Plan.md").read_text())

stale = call("rewrite_note", path="Projects/Plan.md", content="# Plan\n", revision=note["revision"], message="x")
check("a rewrite of a note that changed since it was read is refused", "changed since you read it" in stale.get("error", ""))
fresh = ok(call("read_note", path="Projects/Plan.md"))
check("a rewrite of the current revision works", ok(call("rewrite_note", path="Projects/Plan.md",
                                                         content=fresh["content"] + "\nMore.\n",
                                                         revision=fresh["revision"], message="More")) is not None)
private = ok(call("read_note", path="Private.md"))
check("a rewrite carrying the redaction marker is refused", "marker" in call(
    "rewrite_note", path="Private.md", content=private["content"] + "\nx\n", revision=private["revision"],
    message="x").get("error", ""))
check("an edit next to Justin's secret still works", ok(call("append_to_note", path="Private.md", text="more",
                                                             message="x")) is not None)

before = git("rev-parse", "HEAD")
refusals = [
    call("create_note", path="inbox/key.md", content=f"the key {token('ghp_', 36)}", message="x"),
    call("append_to_note", path="Home.md", text="ssn 123-45-6789", message="x"),
    call("replace_in_note", path="Home.md", old="Justin's line.", new="card 4111 1111 1111 1111", message="x"),
    call("create_note", path="inbox/ok.md", content="fine", message=f"with {token('ghp_', 36)}"),
]
check("secrets in content, text, new and message are refused", all("never goes in the vault" in r.get("error", "")
                                                                   for r in refusals))
check("  ...and nothing was written or committed", git("rev-parse", "HEAD") == before
      and not (VAULT / "inbox" / "key.md").exists() and not (VAULT / "inbox" / "ok.md").exists())
check("a placeholder passes", ok(call("append_to_note", path="Home.md", text="token: `notes/deploy-key`",
                                      message="Say where the key is")) is not None)

moved = ok(call("move_note", path="Projects/Plan.md", new_path="Projects/Roadmap.md", message="Rename the plan"))
home = (VAULT / "Home.md").read_text()
check("a move renames the note and updates links to it", moved and (VAULT / "Projects/Roadmap.md").exists()
      and "[[Roadmap]]" in home and moved["links_updated"] == ["Home.md"])
check("  ...in one commit", sorted(git("show", "--no-renames", "--name-only", "--format=", "HEAD").split())
      == ["Home.md", "Projects/Plan.md", "Projects/Roadmap.md"])
history = ok(call("note_history", path="Projects/Roadmap.md", limit=20))["history"]
check("history follows the move", history[0]["change"] == "moved from Projects/Plan.md"
      and any(h["author"] == "Obsidian Sync" for h in history))
old = ok(call("read_note", path=history[-1]["path"], revision=history[-1]["commit"]))
check("an old version reads by commit, at the path it had then", history[-1]["path"] == "Projects/Plan.md"
      and old and "The lab plan." in old["content"] and "- 3" not in old["content"])

(VAULT / "Justin.md").write_text("written in Obsidian\n")
check("the watch commits a change from Sync on its own", wait_for_commit(int(git("rev-list", "--count", "HEAD")) + 1)
      and git("log", "-1", "--format=%an").strip() == "Obsidian Sync")
status_text = (STATE / "status.json").read_text()
check("status.json says when it last worked, and only its owner reads it",
      "last_ok" in status_text and stat.S_IMODE((STATE / "status.json").stat().st_mode) == 0o600)
check("an unknown operation is refused", not call("delete_note", path="Home.md")["ok"])
check("unknown arguments are refused", "doesn't take" in call("list_notes", nope=1).get("error", ""))
proc.terminate()
proc.wait()

proc = start("1=coordinator")
check("a caller whose uid isn't an agent's is refused", "isn't one of the agents" in call("list_notes").get("error", ""))
proc.terminate()
proc.wait()

proc = start(f"{uid}=engineer", WRITES_PER_HOUR="2")
results = [call("create_note", path=f"inbox/limit-{i}.md", content="x", message="x")["ok"] for i in range(3)]
check("writes past the hourly limit are refused", results == [True, True, False])
check("  ...and the engineer is the author", git("log", "-1", "--format=%ae").strip() == "hermes-engineer@agents.invalid")
proc.terminate()
proc.wait()

# Lists -----------------------------------------------------------------------
W = notes.words
for a, b in [("Eggs", "eggs"), ("egg", "eggs"), ("paper towel", "Paper towels"), ("the milk", "milk"),
             ("2 milk", "milk"), ("some Milk!", "milk"), ("bananna", "banana"), ("berries", "berry"),
             ("cookies", "cookie"), ("glasses", "glass"), ("Sam's", "sam"), ("crème fraîche", "creme fraiche"),
             ("bird's eye chilies", "Bird Eyes Chile"), ("chili", "chile"), ("chilis", "chillies"), ("brocolli", "broccoli"),
             ("fillets", "filet"), ("kiwis", "kiwi")]:
    check(f"{a!r} and {b!r} are the same item", notes.same(W(a), W(b)))
for a, b in [("oat milk", "milk"), ("AA batteries", "AAA batteries"), ("butter", "batter"), ("cat food", "dog food"),
             ("2% milk", "milk"), ("lemons", "melons"), ("pasta", "paste"), ("beer", "berries"), ("batter", "batteries"),
             ("pens", "penne"), ("peas", "peaches")]:
    check(f"{a!r} and {b!r} aren't", not notes.same(W(a), W(b)))
check("oat milk overlaps milk", notes.overlaps(W("oat milk"), W("milk")))
check("bird eye chilis overlaps Bird Eyes Chile peppers", notes.overlaps(W("bird eye chilis"), W("Bird Eyes Chile peppers")))

LISTS = VAULT / "02. Areas" / "Lists"
SHOP = LISTS / "Shopping.md"
XMAS = LISTS / "Christmas Ideas.md"
(VAULT / "Recipes").mkdir()
(VAULT / "Recipes" / "Fish Tacos.md").write_text("---\ntags: [recipe]\n---\n# Fish Tacos\n\nFor two.\n\n"
                                                "## Ingredients\n\n- 1 lb cod\n- corn tortillas\n\n- limes\n\n"
                                                "## Steps\n\n- fry the fish\n")
(VAULT / "Recipe Book.md").write_text("# Breakfast\n\n## Protein Pancakes\n>Make batter\n- 1 banana\n- 4 Eggs\n\n"
                                      "NEW RECIPES TO TRY\n- https://example.com/x\n\n## Chili\n\nSlow cooker.\n\n"
                                      "### Ingredients\n- 1 lb ground beef\n- 1 can beans\n\n### Steps\n- brown it\n")
proc = start(f"{uid}=researcher", LIST_SWEEP_MINUTES="0.04")
made = ok(call("create_list", name="shopping", aliases=["groceries"]))
check("create_list makes the note and links it from the area note", made and SHOP.exists()
      and "aliases: [Groceries]" in SHOP.read_text() and "- [[Shopping]]" in (LISTS / "Lists.md").read_text())
check("  ...in one commit, with its trailers", sorted(f for f in git("show", "--name-only", "--format=", "HEAD").split("\n") if f)
      == ["02. Areas/Lists/Lists.md", "02. Areas/Lists/Shopping.md"]
      and "List: Shopping\nVia: researcher\nTool: create_list\nAgent: researcher" in git("log", "-1", "--format=%b"))
taken = ok(call("create_list", name="Shopping list"))
check("starting a list that's there already uses it, and writes nothing", taken and taken["status"] == "exists"
      and taken["message"] == "You already have the Shopping list." and "commit" not in taken)
check("a lowercase name is capitalized", ok(call("create_list", name="christmas ideas list"))["list"] == "Christmas Ideas"
      and XMAS.exists())
check("an agent can't say who it's for", "via" in call("lists", via="ha").get("error", ""))
check("an unknown list is refused, naming the lists there are",
      call("add_to_list", list="hardware", item="nails").get("error") ==
      "There's no hardware list. Your lists are Christmas Ideas and Shopping.")

added = ok(call("add_to_list", list="groceries", item="some milk"))
check("an add finds the list by an alias, and drops the filler", added and added["status"] == "added"
      and added["message"] == "Added Milk to the Shopping list." and "- [ ] Milk" in SHOP.read_text())
check("  ...and its commit says what was added",
      "List: Shopping\nAdded: Milk\nVia: researcher\nTool: add_to_list" in git("log", "-1", "--format=%b"))
again = ok(call("add_to_list", list="the shopping list", item="MILK"))
check("adding it again changes nothing and says so", again["status"] == "already"
      and again["message"] == "Milk is already on the Shopping list." and SHOP.read_text().count("Milk") == 1)
oat = ok(call("add_to_list", list="shopping", item="oat milk"))
check("a near miss is added, and mentioned", oat["status"] == "added" and oat["similar"] == ["Milk"]
      and oat["message"].endswith("It also has Milk."))
ok(call("add_to_list", list="shopping", item="eggs"))
check("egg is eggs", ok(call("add_to_list", list="shopping", item="an egg"))["status"] == "already")
dog = ok(call("add_to_list", list="shopping", item="food for the dog"))
check("on a flat list, 'for' stays part of the item", dog["item"] == "Food for the dog" and dog["section"] is None
      and "## " not in SHOP.read_text())
check("  ...and items stay together, in order", "- [ ] Milk\n- [ ] Oat milk\n- [ ] Eggs\n- [ ] Food for the dog\n"
      in SHOP.read_text())
check("updated: is today", f"updated: {notes.datetime.date.today().isoformat()}" in SHOP.read_text())

sam = ok(call("add_to_list", list="christmas ideas", item="a necklace for sam"))
check("on an empty list, 'for Sam' is a section", sam["item"] == "Necklace" and sam["section"] == "Sam"
      and "# Christmas Ideas\n\n## Sam\n\n- [ ] Necklace\n" in XMAS.read_text()
      and sam["message"] == "Added Necklace to the Christmas Ideas list, under Sam.")
check("the same item in that section is already there",
      ok(call("add_to_list", list="christmas", item="Necklace", section="sam"))["status"] == "already")
ok(call("add_to_list", list="christmas", item="airtags for mom"))
ok(call("add_to_list", list="christmas", item="earrings for Sam"))
check("an item goes at the end of its section", "## Sam\n\n- [ ] Necklace\n- [ ] Earrings\n\n## Mom\n\n- [ ] Airtags\n"
      in XMAS.read_text())
read = ok(call("read_list", list="christmas"))
check("read_list says the items by section", read["message"] ==
      "The Christmas Ideas list has Necklace and Earrings under Sam; Airtags under Mom.")
check("read_list answers whether an item is on it",
      ok(call("read_list", list="shopping", item="milk"))["message"] == "Yes, Milk is on the Shopping list."
      and ok(call("read_list", list="shopping", item="bread"))["message"] == "No, bread isn't on the Shopping list.")
listed = ok(call("lists"))
check("lists names them and their sections, and counts the open items", listed["message"] ==
      "You have 2 lists: Christmas Ideas and Shopping. Christmas Ideas has sections for Sam and Mom."
      and [(x["name"], x["items"], x["sections"]) for x in listed["lists"]]
      == [("Christmas Ideas", 3, ["Sam", "Mom"]), ("Shopping", 4, [])])

ticked = ok(call("tick_off_list", list="shopping", item="milk"))
check("ticking an item off removes its line, and only that one", ticked["status"] == "removed"
      and "- [ ] Milk\n" not in SHOP.read_text() and "- [ ] Oat milk\n" in SHOP.read_text()
      and "Removed: Milk" in git("log", "-1", "--format=%b"))
check("ticking off what isn't there says so", ok(call("tick_off_list", list="shopping", item="bread"))["message"]
      == "Bread isn't on the Shopping list.")
for op, args in [("append_to_note", {"path": "02. Areas/Lists/Shopping.md", "text": "- [ ] x", "message": "x"}),
                 ("create_note", {"path": "02. Areas/Lists/Tools.md", "content": "x", "message": "x"}),
                 ("replace_in_note", {"path": "02. Areas/Lists/Shopping.md", "old": "Eggs", "new": "x", "message": "x"})]:
    check(f"{op} is refused in the lists folder", "list operations" in call(op, **args).get("error", ""))

multi = ok(call("add_to_list", list="shopping", items=["bread", "eggs", "jam"]))
check("several items are added at once, each checked first", multi and multi["status"] == "added"
      and [(x["item"], x["status"]) for x in multi["items"]] == [("Bread", "added"), ("Eggs", "already"), ("Jam", "added")]
      and multi["message"] == "Added Bread and Jam to the Shopping list. Eggs is already on it.")
check("  ...in one commit", "Added: Bread\nAdded: Jam\n" in git("log", "-1", "--format=%b")
      and git("log", "-1", "--format=%s").strip() == "Add Bread and Jam to Shopping")
check("item and items together are refused", "not both" in call("add_to_list", list="shopping", item="x",
                                                                  items=["y"]).get("error", ""))
none_new = ok(call("add_to_list", list="shopping", items=["bread", "jam"]))
check("adding only what's there writes nothing", none_new["status"] == "already" and "commit" not in none_new
      and none_new["message"] == "Bread and Jam are already on the Shopping list.")
ok(call("add_to_list", list="christmas", items=["a scarf for mom", "a book for sam"]))
check("each item finds its own section", "## Sam\n\n- [ ] Necklace\n- [ ] Earrings\n- [ ] Book\n\n## Mom\n\n"
      "- [ ] Airtags\n- [ ] Scarf\n" in XMAS.read_text())
both = ok(call("tick_off_list", list="shopping", item="bread and jam"))
check("'bread and jam' ticks off both, when both are on the list", both["status"] == "removed"
      and both["message"] == "Ticked Bread and Jam off the Shopping list."
      and "Bread" not in SHOP.read_text() and "Jam" not in SHOP.read_text())
partly = ok(call("tick_off_list", list="shopping", items=["food for the dog", "caviar"]))
check("ticking several off says what wasn't there", partly["message"] ==
      "Ticked Food for the dog off the Shopping list. Caviar isn't on it.")

# Said loosely: another spelling, fewer words, or only something like it.
ok(call("add_to_list", list="shopping", items=["Bird Eyes Chile peppers", "bell peppers", "butter", "tomato paste"]))
check("is-it-there finds an item said another way", ok(call("read_list", list="shopping", item="bird eye chilies"))
      ["message"] == "Yes, Bird Eyes Chile peppers is on the Shopping list.")
count = int(git("rev-list", "--count", "HEAD"))
like = ok(call("tick_off_list", list="shopping", item="thai chilies"))
check("a tick of only something like an item asks, and saves nothing", like["status"] == "maybe"
      and like["message"] == "Did you mean Bird Eyes Chile peppers?" and "commit" not in like
      and like["items"][0]["maybe"] == ["Bird Eyes Chile peppers"] and int(git("rev-list", "--count", "HEAD")) == count)
check("  ...and asks which, when it's part of several", ok(call("tick_off_list", list="shopping", item="peppers"))
      ["message"] == "Did you mean Bird Eyes Chile peppers or Bell peppers?")
check("  ...even with no list named", ok(call("tick_off_list", item="thai chilies"))["list"] == "Shopping")
check("  ...while pasta isn't Tomato paste", ok(call("tick_off_list", list="shopping", item="pasta"))["message"]
      == "Pasta isn't on the Shopping list.")
mixed = ok(call("tick_off_list", list="shopping", items=["butter", "thai chilies"]))
check("  ...ticking off the rest first, with the question last", mixed["status"] == "removed" and mixed["message"]
      == "Ticked Butter off the Shopping list. Did you mean Bird Eyes Chile peppers?" and "Butter" not in SHOP.read_text())
loose = ok(call("tick_off_list", list="shopping", item="bird eye chiles", dropped=True))
check("a tick finds an item said another way", loose["status"] == "removed"
      and loose["message"] == "Took Bird Eyes Chile peppers off the Shopping list." and "Chile" not in SHOP.read_text())
check("a move asks too", call("move_on_list", list="shopping", item="red peppers", to_list="christmas ideas")
      .get("error") == "Did you mean Bell peppers?")
ok(call("tick_off_list", list="shopping", items=["bell peppers", "tomato paste"]))

tacos = ok(call("find_recipe", query="things for tacos"))
check("find_recipe finds a recipe note by its title, with the list under Ingredients", tacos and
      [r["title"] for r in tacos["recipes"]] == ["Fish Tacos"]
      and tacos["recipes"][0]["ingredients"] == ["1 lb cod", "corn tortillas", "limes"]
      and tacos["message"] == "Found Fish Tacos in your recipes.")
chili = ok(call("find_recipe", query="chili"))
check("  ...and a recipe in the Recipe Book, by its Ingredients heading", chili["recipes"] and
      chili["recipes"][0]["title"] == "Chili" and chili["recipes"][0]["ingredients"] == ["1 lb ground beef", "1 can beans"])
pancakes = ok(call("find_recipe", query="protein pancakes"))
check("  ...or by the list right under its heading, and no further", pancakes["recipes"][0]["ingredients"]
      == ["1 banana", "4 Eggs"])
check("  ...while a recipe's own Steps heading isn't a recipe, nor a heading with recipes under it",
      not ok(call("find_recipe", query="steps"))["recipes"] and not ok(call("find_recipe", query="breakfast"))["recipes"])
check("  ...and says when there's none", ok(call("find_recipe", query="lasagna"))["message"]
      == "There's no recipe for lasagna in your notes.")

# Open requests: starting a list that exists, lists left out, and fixing things.
XSHOP = LISTS / "Christmas Shopping.md"
HUB = LISTS / "Lists.md"


def body():
    return git("log", "-1", "--format=%b")


check("a name that shares a word with another list's gets a question",
      call("create_list", name="christmas shopping").get("error") ==
      "You already have the Christmas Ideas list. Should I use it, or start a separate Christmas Shopping list?")
hw = ok(call("create_list", name="hardware shopping", items=["screws", "wd-40"]))
check("  ...but a word like 'shopping' isn't enough", hw and hw["status"] == "created"
      and "- [ ] Screws\n- [ ] Wd-40\n" in (LISTS / "Hardware Shopping.md").read_text()
      and hw["message"] == "Started a list called Hardware Shopping. Added Screws and Wd-40 to it.")
xs = ok(call("create_list", name="christmas shopping", separate=True, sections=["mom", "dana"],
             items=["pick out a gift for mom", "pick out a gift for dana", "a scarf for theo"]))
check("separate starts it anyway, with its sections and items in one commit", xs and xs["status"] == "created"
      and "# Christmas Shopping\n\n## Mom\n\n- [ ] Pick out a gift\n\n## Dana\n\n- [ ] Pick out a gift\n\n"
          "## Theo\n\n- [ ] Scarf\n" in XSHOP.read_text()
      and xs["message"] == "Started a list called Christmas Shopping, with sections for Mom, Dana and Theo. "
                           "Added Pick out a gift under Mom and Dana and Scarf under Theo to it."
      and "Added-section: Mom\nAdded-section: Dana\nAdded-section: Theo\nAdded: Pick out a gift\n" in body()
      and "- [[Christmas Shopping]]" in HUB.read_text())
mob = ok(call("add_to_list", list="christmas shopping", item="a necklace for mob"))
check("a new section a letter away from another is pointed out", mob["section"] == "Mob"
      and mob["message"] == "Added Necklace to the Christmas Shopping list, under Mob. There's also a Mom section. "
                            "Should I merge it with Mob, keeping both their items?"
      and mob["near_sections"] == ["Mom"])
again = ok(call("create_list", name="Christmas shopping", sections=["Mom", "Dana", "Ruby"],
                items=["pick out a gift for ruby"]))
check("starting it again adds only what's new", again and again["status"] == "exists"
      and again["added_sections"] == ["Ruby"] and XSHOP.read_text().count("## Mom") == 1
      and "## Ruby\n\n- [ ] Pick out a gift\n" in XSHOP.read_text()
      and again["message"] == "You already have the Christmas Shopping list. I added sections for Ruby. "
                              "Added Pick out a gift to it, under Ruby.")
merged = ok(call("rename_on_list", list="christmas shopping", old="mob", new="mom"))
check("renaming a section to one that exists merges them", merged and "## Mob" not in XSHOP.read_text()
      and "## Mom\n\n- [ ] Pick out a gift\n- [ ] Necklace\n" in XSHOP.read_text()
      and merged["message"] == "Merged Mob into Mom on the Christmas Shopping list, moving Necklace."
      and "Renamed: Mob -> Mom" in body())
check("a section is renamed", ok(call("rename_on_list", list="christmas shopping", old="dana", new="dayna"))["message"]
      == "Renamed Dana to Dayna on the Christmas Shopping list." and "## Dayna\n" in XSHOP.read_text())
check("an item is renamed, keeping its box", ok(call("rename_on_list", list="christmas shopping", old="scarf",
                                                     new="wool scarf"))["message"]
      == "Renamed Scarf to Wool scarf on the Christmas Shopping list." and "- [ ] Wool scarf\n" in XSHOP.read_text())
ruby = ok(call("add_to_list", item="a book for ruby"))
check("an add with no list goes to the one list with that person", ruby and ruby["list"] == "Christmas Shopping"
      and "## Ruby\n\n- [ ] Pick out a gift\n- [ ] Book\n" in XSHOP.read_text())
check("  ...and asks when more than one has them", call("add_to_list", item="a candle for mom").get("error", "")
      .startswith("Which list should that go on: Christmas Ideas, Christmas Shopping, Hardware Shopping or Shopping"))
ok(call("add_to_list", list="christmas shopping", item="book", section="theo"))
check("ticking an item that's under two people asks which",
      call("tick_off_list", list="christmas shopping", item="book").get("error")
      == "Which Book: the one under Theo or under Ruby?")
dropped = ok(call("tick_off_list", list="christmas shopping", item="book", section="theo", dropped=True))
check("  ...and a section says; dropped isn't a purchase", dropped["message"] == "Took Book off the Christmas Shopping list."
      and "Dropped: Book" in body() and "Removed:" not in body() and "## Ruby\n\n- [ ] Pick out a gift\n- [ ] Book\n"
      in XSHOP.read_text())
check("dropped is true or false", "true or false" in call("tick_off_list", list="shopping", item="eggs",
                                                          dropped="yes").get("error", ""))
screws = ok(call("tick_off_list", item="screws"))
check("a tick with no list finds the list the item is on", screws and screws["list"] == "Hardware Shopping"
      and "Screws" not in (LISTS / "Hardware Shopping.md").read_text())
check("  ...and says when it's on none", call("tick_off_list", item="caviar").get("error")
      == "Caviar isn't on any of your lists.")
ok(call("add_to_list", list="hardware shopping", item="heavy duty tape"))
check("  ...and finds the one item a few words are part of", ok(call("tick_off_list", item="duty tape", dropped=True))
      .get("list") == "Hardware Shopping" and "tape" not in (LISTS / "Hardware Shopping.md").read_text())
moved = ok(call("move_on_list", list="christmas shopping", item="a wool scarf for theo", to_section="ruby"))
check("an item moves to another section", moved and moved["message"]
      == "Moved Wool scarf from Theo to Ruby on the Christmas Shopping list."
      and "## Ruby\n\n- [ ] Pick out a gift\n- [ ] Book\n- [ ] Wool scarf\n" in XSHOP.read_text()
      and "Moved: Wool scarf (Theo -> Ruby)" in body())
gone = ok(call("tick_off_list", list="christmas shopping", section="theo"))
check("an empty section is taken off", gone["message"] == "Took Theo off the Christmas Shopping list."
      and "## Theo" not in XSHOP.read_text() and "Dropped-section: Theo" in body())
check("  ...one with items asks first", call("tick_off_list", list="christmas shopping", section="ruby").get("error")
      == "Ruby still has Pick out a gift, Book and Wool scarf on the Christmas Shopping list. "
         "Should I take those off too?")
check("  ...also when it's named as the item ('take Ruby off the list')",
      call("tick_off_list", list="christmas shopping", item="ruby").get("error", "").startswith("Ruby still has"))
check("  ...even with no list named", call("tick_off_list", item="ruby").get("error", "").startswith("Ruby still has"))
gone = ok(call("tick_off_list", list="christmas shopping", section="ruby", with_items=True))
check("  ...and goes with with_items, its items dropped", gone["message"]
      == "Took Ruby off the Christmas Shopping list, with Pick out a gift, Book and Wool scarf."
      and "## Ruby" not in XSHOP.read_text() and "Dropped: Wool scarf" in body()
      and not XSHOP.read_text().endswith("\n\n"))
across = ok(call("move_on_list", list="hardware shopping", item="wd-40", to_list="shopping"))
check("an item moves to another list, in one commit", across and across["message"]
      == "Moved Wd-40 from the Hardware Shopping list to the Shopping list." and "- [ ] Wd-40\n" in SHOP.read_text()
      and "Wd-40" not in (LISTS / "Hardware Shopping.md").read_text()
      and sorted(f for f in git("show", "--name-only", "--format=", "HEAD").split("\n") if f)
      == ["02. Areas/Lists/Hardware Shopping.md", "02. Areas/Lists/Shopping.md"])
renamed = ok(call("rename_on_list", list="hardware shopping", old="hardware shopping", new="hardware store"))
check("a list is renamed: its note, its heading and its link", renamed and renamed["message"]
      == "Renamed the Hardware Shopping list to Hardware Store." and (LISTS / "Hardware Store.md").exists()
      and not (LISTS / "Hardware Shopping.md").exists() and "# Hardware Store\n" in (LISTS / "Hardware Store.md").read_text()
      and "- [[Hardware Store]]" in HUB.read_text() and "Hardware Shopping" not in HUB.read_text())
check("archiving a list with items on it asks first", call("archive_list", list="christmas shopping").get("error")
      == "The Christmas Shopping list still has Pick out a gift, Necklace and Pick out a gift on it. "
         "Should I archive it anyway?")
archived = ok(call("archive_list", list="hardware store"))
check("an archived list moves to the archive and off the hub", archived and archived["message"]
      == "Archived the Hardware Store list." and (VAULT / "07. Archive" / "Lists" / "Hardware Store.md").exists()
      and not (LISTS / "Hardware Store.md").exists() and "Hardware Store" not in HUB.read_text()
      and "Archived: 07. Archive/Lists/Hardware Store.md" in body())
check("  ...and isn't found any more", call("read_list", list="hardware store").get("error", "")
      .startswith("There's no hardware store list."))
check("a question that names no list looks on all of them", ok(call("read_list", item="necklace"))["message"]
      == "Yes, Necklace is on the Christmas Ideas list under Sam and the Christmas Shopping list under Mom.")

SHOP.write_text(SHOP.read_text().replace("- [ ] Oat milk", "- [x] Oat milk"))
back = ok(call("add_to_list", list="shopping", item="oat milk"))
check("adding what was ticked in Obsidian puts it back", back["status"] == "back" and "- [ ] Oat milk" in SHOP.read_text())
count = int(git("rev-list", "--count", "HEAD"))
SHOP.write_text(SHOP.read_text().replace("- [ ] Eggs", "- [x] Eggs"))
check("a tick from Obsidian is committed as Sync", wait_for_commit(count + 1) and "[x] Eggs" in SHOP.read_text())
for _ in range(600):  # up to 30 s; the sweep writes the note first and commits it after
    if "Eggs" not in SHOP.read_text() and git("log", "-1", "--format=%an").strip() == "Lists sweep":
        break
    time.sleep(0.05)
check("  ...and swept out once the note has been quiet", "Eggs" not in SHOP.read_text()
      and git("log", "-1", "--format=%an|%b").startswith("Lists sweep|List: Shopping\nRemoved: Eggs\nVia: obsidian"))
proc.terminate()
proc.wait()

proc = start("1=coordinator", NOTES_LIST_CALLERS=f"{uid}=lists-gateway")
check("a list-only caller can't use the other operations", "only use the list operations" in
      call("list_notes").get("error", ""))
check("  ...says which client it's for", "via" in call("add_to_list", list="shopping", item="bread").get("error", ""))
check("  ...can look up recipes", ok(call("find_recipe", query="tacos", via="ha"))["recipes"][0]["title"] == "Fish Tacos")
bread = ok(call("add_to_list", list="shopping", item="bread", via="ha"))
check("  ...and its adds are its own, for that client", bread and bread["status"] == "added"
      and git("log", "-1", "--format=%an|%ae").strip() == "Lists gateway|lists-gateway@lists.invalid"
      and "Via: ha\nTool: add_to_list" in git("log", "-1", "--format=%b") and "Agent:" not in git("log", "-1", "--format=%b"))
check("  ...and can fix things too", ok(call("rename_on_list", list="christmas shopping", old="dayna", new="dana",
                                              via="ha"))["message"] == "Renamed Dayna to Dana on the Christmas Shopping list.")
proc.terminate()
proc.wait()

# The scanner -------------------------------------------------------------------
posts, run_status = [], ["issue_created"]


class Paperclip(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer monitor-key":
            self.send_response(401)
            self.end_headers()
        elif self.path == "/api/agents/me":
            self.reply({"id": "mon", "companyId": "co"})
        else:
            self.reply([{"id": "r1", "title": "Look into {{count}} vault finding(s)", "assigneeAgentId": "mon",
                         "status": "active"}])

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        posts.append(body)
        self.reply({"status": run_status[0]})


httpd = ThreadingHTTPServer(("127.0.0.1", 0), Paperclip)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
creds = TMP / "creds"
creds.mkdir()
(creds / "paperclip-key").write_text("monitor-key\n")
scan_env = {**os.environ, "NOTES_SERVICE": str(SERVICE), "PAPERCLIP_URL": f"http://127.0.0.1:{httpd.server_port}",
            "ROUTINE_TITLE": "Look into {{count}} vault finding(s)", "CREDENTIALS_DIRECTORY": str(creds)}


def scan(*args, **env):
    return subprocess.run([sys.executable, "-I", str(SCANNER), *args], env={**scan_env, **env},
                          capture_output=True, text=True)


(VAULT / "Money.md").write_text("pay with 4111 1111 1111 1111\n")
subprocess.run(["git", "-C", str(VAULT), "add", "-A"], check=True)
subprocess.run(["git", "-C", str(VAULT), "-c", "user.name=Obsidian Sync", "-c", "user.email=sync@notes.invalid",
                "commit", "-qm", "Obsidian Sync: 1 file(s)"], check=True)

dry = scan("--dry-run")
check("the dry run finds the old GitHub token and the card", dry.returncode == 0
      and ":Private.md:3@" in dry.stdout and "private:card:Money.md:1@" in dry.stdout and ":sync" in dry.stdout)
check("  ...never prints a value", ghp not in dry.stdout and "4111" not in dry.stdout)
check("  ...and starts and writes nothing", not posts and not (STATE / "scan-state.json").exists())

first = scan()
check("a pass hands the findings to the monitor", first.returncode == 0 and len(posts) == 1
      and posts[0]["variables"]["count"] >= 2 and posts[0]["idempotencyKey"].startswith("notes-scan:"))
check("  ...without a value in what it sends", ghp not in json.dumps(posts) and "4111" not in json.dumps(posts))
check("a second pass starts nothing", scan().returncode == 0 and len(posts) == 1)

(VAULT / "Who.md").write_text("ssn 123-45-6789\n")
subprocess.run(["git", "-C", str(VAULT), "add", "-A"], check=True)
subprocess.run(["git", "-C", str(VAULT), "-c", "user.name=Researcher (agent)",
                "-c", "user.email=hermes-researcher@agents.invalid", "commit", "-qm", "x"], check=True)
run_status[0] = "skipped"
scan()
state = json.loads((STATE / "scan-state.json").read_text())
check("a skipped run keeps the finding pending, under the agent's name",
      len(posts) == 2 and any(c.startswith("private:ssn:Who.md:1@") and c.endswith(":researcher") for c in state["pending"]))
run_status[0] = "issue_created"
scan()
check("  ...and hands it over on a later pass", len(posts) == 3 and not json.loads(
    (STATE / "scan-state.json").read_text())["pending"])
dry_codes = [line for line in scan("--dry-run").stdout.splitlines() if ":" in line and " " not in line.split(":")[0]]
allowed = scan("--dry-run", SCAN_ALLOW=",".join(dry_codes))
check("codes in SCAN_ALLOW aren't reported", "0 finding(s)" in allowed.stdout)
for name in ("scan-state.json", "scan-status.json"):
    text = (STATE / name).read_text()
    check(f"{name} holds no value and only its owner reads it", ghp not in text and "4111" not in text
          and stat.S_IMODE((STATE / name).stat().st_mode) == 0o600)

httpd.shutdown()
if failures:
    sys.exit(f"{len(failures)} check(s) failed")
print("all checks passed")
