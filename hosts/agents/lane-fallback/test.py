#!/usr/bin/env python3
"""Runs lane-fallback.py against a fake Paperclip.

One issue for each case: moved down its lanes with the next effort and
reviewer, put in its class's repo project on the way, back to the
coordinator without a class, left on its last lane, a next lane that's
paused, runs that aren't its business, and directions for a new look,
under or beside the issue that waits on them, cancelled so it goes on.
A second pass changes nothing.

usage: test.py <lane-fallback.py>
"""
import datetime
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCRIPT = sys.argv[1]
CID = "c1"
NOW = datetime.datetime.now(datetime.timezone.utc)
KEY = "coordinator-key"


def ago(hours):
    return (NOW - datetime.timedelta(hours=hours)).isoformat().replace("+00:00", "Z")


ROUTING = {
    "classes": {
        "code-large": {"repo": None, "review": True, "lanes": [
            {"agent": "Codex", "harness": True, "override": {"adapterConfig": {"modelReasoningEffort": "high"}}},
            {"agent": "Claude Code", "harness": True, "override": {"adapterConfig": {"effort": "high"}}}]},
        "nix-infra": {"repo": "nixconfig", "review": True, "lanes": [
            {"agent": "Infra", "harness": False, "override": None},
            {"agent": "Codex", "harness": True, "override": {"adapterConfig": {"modelReasoningEffort": "high"}}},
            {"agent": "Claude Code", "harness": True, "override": {"adapterConfig": {"effort": "high"}}}]},
        "ui": {"repo": None, "review": True, "design": "Designer", "lanes": [
            {"agent": "Codex", "harness": True, "override": {"adapterConfig": {"modelReasoningEffort": "medium"}}},
            {"agent": "Grok Build", "harness": True, "override": {"adapterConfig": {"reasoningEffort": "medium"}}}]},
        "web": {"repo": None, "review": True, "design": "Designer", "lanes": [
            {"agent": "Claude Code", "harness": True, "override": {"adapterConfig": {"effort": "high"}}},
            {"agent": "Codex", "harness": True, "override": {"adapterConfig": {"modelReasoningEffort": "high"}}}]},
        "big-read": {"repo": None, "review": False, "lanes": [
            {"agent": "Codex", "harness": True, "override": {"adapterConfig": {"modelReasoningEffort": "medium"}}},
            {"agent": "Claude Code", "harness": True, "override": {"adapterConfig": {"effort": "medium"}}}]},
    },
    "reviewers": {"Codex": "Reviewer", "Claude Code": "Codex", "Infra": "Reviewer", "Grok Build": "Reviewer"},
}
AGENTS = [
    {"id": "coord", "name": "Coordinator", "companyId": CID, "status": "idle"},
    {"id": "codex", "name": "Codex", "status": "error"},
    {"id": "claude", "name": "Claude Code", "status": "idle"},
    {"id": "grok", "name": "Grok Build", "status": "paused"},
    {"id": "infra", "name": "Infra", "status": "idle"},
    {"id": "rev", "name": "Reviewer", "status": "idle"},
    {"id": "designer", "name": "Designer", "status": "idle"},
]
REVIEW = {"stages": [{"id": "s1", "type": "review", "participants": [{"type": "agent", "agentId": "rev"}]}],
          "maxReviewRounds": 2}
DESIGN = {"stages": [{"id": "s0", "type": "review", "participants": [{"type": "agent", "agentId": "designer"}]},
                     {"id": "s1", "type": "review", "participants": [{"type": "agent", "agentId": "codex"}]}],
          "maxReviewRounds": 2}


def issue(n, assignee, cls, project="p-app", policy=REVIEW, status="in_progress"):
    return {"id": f"i{n}", "identifier": f"LAB-{n}", "assigneeAgentId": assignee, "status": status,
            "kvLabels": {"class": cls} if cls else {}, "labels": [{"id": "l-change", "name": "change"}],
            "projectId": project,
            "executionPolicy": json.loads(json.dumps(policy)) if policy else None}


def run(n, agent, issue_id, code="provider_quota", hours=1, status="failed"):
    return {"id": f"r{n}", "agentId": agent, "issueId": issue_id, "status": status, "errorCode": code,
            "finishedAt": ago(hours)}


class Fake:
    def __init__(self):
        self.issues = {i["id"]: i for i in [
            issue(1, "codex", "code-large"),                 # moves to Claude Code, Codex reviews
            issue(2, "codex", "nix-infra", project=None),    # moves, and into nixconfig's project
            issue(3, "claude", "code-large"),                # last lane: waits
            issue(4, "codex", None),                         # no class: back to the coordinator
            issue(5, "codex", "ui"),                         # next lane paused: waits
            issue(6, "claude", "code-large"),                # already moved on from Codex
            issue(7, "codex", "big-read", policy=None),      # no review stage
            issue(8, "codex", "code-large"),                 # not a quota failure
            issue(9, "codex", "code-large"),                 # too old
            issue(10, "codex", "made-up"),                   # a class the table doesn't have
            dict(issue(11, "codex", None), kvLabels={"eval": "duration"}),  # an eval run: stays
            issue(12, "claude", "web", policy=DESIGN),       # moves to Codex; Designer stays, Reviewer reads code
            # A new look: LAB-13 waits on its directions, LAB-14, under it;
            # LAB-16 on LAB-17's and on LAB-18 too; LAB-15's block nothing.
            # LAB-19 is a child of the Coordinator's LAB-21, so its directions,
            # LAB-20, sit beside it, under LAB-21, which waits only on LAB-19.
            dict(issue(13, "claude", "ui", status="blocked"), blockedBy=[{"id": "i14", "identifier": "LAB-14", "status": "in_progress"}]),
            dict(issue(14, "codex", None, policy=None), kvLabels={"directions": "LAB-13"}, parentId="i13",
                 blocks=[{"id": "i13", "identifier": "LAB-13", "status": "blocked"}]),
            dict(issue(15, "codex", None, policy=None), kvLabels={"directions": "1"}),
            dict(issue(16, "claude", "ui", status="blocked"), blockedBy=[{"id": "i17", "identifier": "LAB-17", "status": "in_progress"},
                                                                       {"id": "i18", "identifier": "LAB-18", "status": "todo"}]),
            dict(issue(17, "codex", None, policy=None), kvLabels={"directions": "LAB-16"}, parentId="i16",
                 blocks=[{"id": "i16", "identifier": "LAB-16", "status": "blocked"}]),
            issue(18, "infra", "nix-infra", status="todo"),
            dict(issue(19, "codex", "ui", status="blocked"), parentId="i21",
                 blockedBy=[{"id": "i20", "identifier": "LAB-20", "status": "in_progress"}]),
            dict(issue(20, "claude", None, policy=None), kvLabels={"directions": "LAB-19"}, parentId="i21",
                 blocks=[{"id": "i19", "identifier": "LAB-19", "status": "blocked"}]),
            dict(issue(21, "coord", None, project=None, policy=None, status="blocked"),
                 blockedBy=[{"id": "i19", "identifier": "LAB-19", "status": "blocked"}]),
        ]}
        self.runs = [run(1, "codex", "i1"), run(2, "codex", "i2"), run(3, "claude", "i3"), run(4, "codex", "i4"),
                     run(5, "codex", "i5"), run(6, "codex", "i6"), run(7, "codex", "i7"),
                     run(8, "codex", "i8", code="adapter_failed"), run(9, "codex", "i9", hours=72),
                     run(10, "codex", "i1", status="succeeded", code=None), run(11, "codex", "i10"),
                     run(12, "codex", "i11"), run(13, "claude", "i12"), run(14, "codex", "i14"),
                     run(15, "codex", "i15"), run(16, "codex", "i17"), run(17, "claude", "i20")]
        self.patches = []
        self.lock = threading.Lock()

    def handle(self, method, path, query, body, auth):
        assert auth == KEY, "the coordinator's key"
        if path == "/api/agents/me":
            return 200, AGENTS[0]
        if path == f"/api/companies/{CID}/agents":
            return 200, AGENTS
        if path == f"/api/companies/{CID}/projects":
            return 200, [{"id": "p-nix", "name": "nixconfig"}, {"id": "p-app", "name": "app"}]
        if path == f"/api/companies/{CID}/heartbeat-runs":
            return 200, self.runs
        if path.startswith("/api/issues/"):
            found = self.issues[path.rsplit("/", 1)[1]]
            if method == "PATCH":
                self.patches.append((found["identifier"], body))
                found.update({k: v for k, v in body.items() if k != "comment"})
            return 200, found
        return 404, {"error": path}


def serve(fake):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self):
            url = urllib.parse.urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            auth = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
            with fake.lock:
                try:
                    status, out = fake.handle(self.command, url.path, urllib.parse.parse_qs(url.query), body, auth)
                except AssertionError as err:
                    status, out = 500, {"error": str(err)}
            data = json.dumps(out).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_PATCH = respond

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


failures = []


def check(what, ok):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


fake = Fake()
server = serve(fake)
tmp = pathlib.Path(tempfile.mkdtemp())
(tmp / "creds").mkdir()
(tmp / "creds" / "paperclip-key").write_text(KEY + "\n")
(tmp / "routing.json").write_text(json.dumps(ROUTING))
(tmp / "state").mkdir()
env = {**os.environ, "PAPERCLIP_URL": f"http://127.0.0.1:{server.server_address[1]}",
       "ROUTING": str(tmp / "routing.json"), "STATE_DIRECTORY": str(tmp / "state"),
       "CREDENTIALS_DIRECTORY": str(tmp / "creds")}


def lane_fallback():
    proc = subprocess.run([sys.executable, "-I", SCRIPT], env=env, capture_output=True, text=True, timeout=60)
    print(proc.stdout + proc.stderr)
    return proc


proc = lane_fallback()
check("a pass with work to do exits 0", proc.returncode == 0)
patches = dict(fake.patches)
one = patches.get("LAB-1", {})
check("moves an issue to its class's next lane, with that lane's effort",
      one.get("assigneeAgentId") == "claude" and one.get("assigneeAdapterOverrides") == {"adapterConfig": {"effort": "high"}}
      and one.get("status") == "todo")
check("  ...and has the new writer's reviewer review it",
      one.get("executionPolicy", {}).get("stages", [{}])[0].get("participants") == [{"type": "agent", "agentId": "codex"}]
      and one.get("executionPolicy", {}).get("maxReviewRounds") == 2)
check("  ...and says so on the issue",
      "Codex ran out of its plan's allowance partway through this issue, so it moves to Claude Code, the next lane "
      "for code-large, at high effort, with Codex reviewing." in one.get("comment", ""))
two = patches.get("LAB-2", {})
check("a CLI agent's lane puts an issue with no project in its class's repo project",
      two.get("assigneeAgentId") == "claude" and two.get("projectId") == "p-nix")
check("the last lane leaves the issue where it is, saying why",
      set(patches.get("LAB-3", {})) == {"comment"} and "waits here until that plan resets" in patches["LAB-3"]["comment"])
four = patches.get("LAB-4", {})
check("an issue without a class goes back to the coordinator",
      four.get("assigneeAgentId") == "coord" and four.get("assigneeAdapterOverrides") is None
      and "has no class" in four.get("comment", ""))
check("  ...and so does one whose class the table doesn't have",
      patches.get("LAB-10", {}).get("assigneeAgentId") == "coord"
      and "the class made-up, which the routing table doesn't have" in patches["LAB-10"].get("comment", ""))
check("a paused next lane counts as none", set(patches.get("LAB-5", {})) == {"comment"})
twelve = patches.get("LAB-12", {}).get("executionPolicy", {}).get("stages", [])
check("a class with a design review keeps the Designer's stage and swaps only the code review's",
      [s["id"] for s in twelve] == ["s0", "s1"]
      and twelve[0]["participants"] == [{"type": "agent", "agentId": "designer"}]
      and twelve[1]["participants"] == [{"type": "agent", "agentId": "rev"}])
check("an issue that's moved on, a run that isn't about quota, and an old run are left alone",
      not {"LAB-6", "LAB-8", "LAB-9"} & set(patches))
seven = patches.get("LAB-7", {})
check("a class with no review stage moves without one", seven.get("assigneeAgentId") == "claude"
      and "executionPolicy" not in seven and "reviewing" not in seven.get("comment", ""))
check("a lane eval run stays on its lane, saying why",
      set(patches.get("LAB-11", {})) == {"comment"} and "lane eval run" in patches["LAB-11"]["comment"])
order = [name for name, _ in fake.patches]
thirteen, fourteen = patches.get("LAB-13", {}), patches.get("LAB-14", {})
check("directions that run out are taken off what their parent waits on, and it's ready to go on",
      thirteen.get("blockedByIssueIds") == [] and thirteen.get("status") == "todo"
      and "assigneeAgentId" not in thirteen and "make the directions yourself" in thirteen.get("comment", ""))
check("  ...then cancelled, not moved down a lane, saying why",
      fourteen.get("status") == "cancelled" and "assigneeAgentId" not in fourteen
      and "LAB-13 goes on without it" in fourteen.get("comment", "")
      and "LAB-13" in order and "LAB-14" in order and order.index("LAB-13") < order.index("LAB-14"))
check("  ...and a parent that waits on something else too keeps waiting on that",
      patches.get("LAB-16", {}).get("blockedByIssueIds") == ["i18"] and "status" not in patches["LAB-16"]
      and patches.get("LAB-17", {}).get("status") == "cancelled")
nineteen, twenty = patches.get("LAB-19", {}), patches.get("LAB-20", {})
check("directions beside the issue that waits on them free that issue, not their parent",
      nineteen.get("blockedByIssueIds") == [] and nineteen.get("status") == "todo"
      and "LAB-21" not in patches and twenty.get("status") == "cancelled"
      and "LAB-19 goes on without it" in twenty.get("comment", ""))
check("directions that block nothing are just cancelled",
      patches.get("LAB-15", {}).get("status") == "cancelled" and patches["LAB-15"]["comment"].endswith("so this is cancelled."))

before = len(fake.patches)
proc = lane_fallback()
check("a second pass changes nothing", proc.returncode == 0 and len(fake.patches) == before)
check("it keeps which runs it handled", set(json.loads((tmp / "state" / "handled.json").read_text()))
      == {"r1", "r2", "r3", "r4", "r5", "r6", "r7", "r11", "r12", "r13", "r14", "r15", "r16", "r17"})

server.shutdown()
if failures:
    sys.exit(f"{len(failures)} check(s) failed")
print("all checks passed")
