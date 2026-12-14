#!/usr/bin/env python3
"""Move an issue down its class's lanes when a CLI agent's plan runs out.

When Claude Code or Codex runs out of its plan's allowance partway through
an issue, Paperclip fails the run with errorCode provider_quota and holds
the issue until that plan resets. This finds those runs and moves each
issue to its class's next lane, as the routing table says
(scripts/agents/routing.json, resolved by hosts/agents/routing.nix): the
next agent with its effort, the class's repo project if the issue has none
and the agent needs one, and the reviewer for the new writer. It says so on
the issue.

The class is the issue's key-value label `class`, which the coordinator
sets. An issue without one the table knows goes back to the coordinator to
route again. One already on its class's last lane stays where it is, and
waits for the plan to reset. So does a lane eval run (key-value label
`eval`): running out is part of what the evaluator scores.

A directions issue (key-value label `directions`) is a cheap first try at
a new look, for the issue above it, which waits on it. It doesn't move
down any lanes: it's taken off what its parent waits on, then cancelled,
and the parent goes on without it. In that order, because Paperclip never
counts a cancelled issue as done, so a parent still waiting on one would
wait for good. Cancelling it wakes the parent.

Each failed run is handled once; their ids are kept in STATE_DIRECTORY.

Environment: PAPERCLIP_URL, ROUTING (the resolved table), STATE_DIRECTORY,
CREDENTIALS_DIRECTORY (paperclip-key: the coordinator's key, since moving
issues is the coordinator's job).
"""
import datetime
import json
import os
import pathlib
import sys
import urllib.error
import urllib.request

QUOTA = "provider_quota"
# Runs older than this are someone else's history by now.
WINDOW = datetime.timedelta(days=2)
KEEP = 1000


class Paperclip:
    def __init__(self, base, key):
        self.base = base.rstrip("/")
        self.key = key

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.key}")
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as err:
            raise RuntimeError(f"{method} {path.split('?')[0]}: HTTP {err.code} {err.read().decode(errors='replace')[:300]}")
        return json.loads(raw) if raw else None


def parse(moment):
    return datetime.datetime.fromisoformat(moment.replace("Z", "+00:00"))


def effort_of(override):
    return next(iter(((override or {}).get("adapterConfig") or {}).values()), None)


def with_reviewer(policy, reviewer_id, keep=()):
    """The issue's execution policy with its code review's agent swapped for the new reviewer.

    A stage with an agent in keep is the class's design review, which stays
    whoever writes."""
    out = json.loads(json.dumps(policy))
    for stage in out.get("stages") or []:
        agents = {p.get("agentId") for p in stage.get("participants") or [] if p.get("type") == "agent"}
        if stage.get("type") == "review" and not agents & set(keep):
            stage["participants"] = [p if p.get("type") != "agent" else {**p, "agentId": reviewer_id}
                                     for p in stage.get("participants") or []]
    return out


def directions(pc, issue, writer):
    """The patches that let the issues waiting on a directions issue go on without it.

    I find them by what the directions issue blocks, not by its parent: Paperclip
    keeps agents' issues two levels deep, so when the writer's issue is itself a
    child, the directions issue lands beside it (LAB-240 beside LAB-239).
    """
    out, me, done = [], issue["identifier"], ("done", "cancelled")
    waiting = [pc.call("GET", f"/api/issues/{b['id']}") for b in issue.get("blocks") or []
               if b.get("status") not in done]
    waiting = [w for w in waiting if w.get("status") not in done]
    for w in waiting:
        waits = [b["id"] for b in w.get("blockedBy") or [] if b.get("id") != issue["id"]]
        ready = not waits and w.get("status") not in ("in_progress", "in_review")
        out.append((w["id"], {
            "blockedByIssueIds": waits, **({"status": "todo"} if ready else {}),
            "comment": f"{writer} ran out of its plan's allowance before it finished {me}'s directions, "
                       f"so {me} is cancelled and this goes on without it: make the directions yourself, "
                       'as "Planning a look" says.'}))
    names = " and ".join(w["identifier"] for w in waiting)
    out.append((issue["id"], {
        "status": "cancelled",
        "comment": f"{writer} ran out of its plan's allowance partway through these directions. They were a "
                   "cheap first try, not worth waiting on, so this is cancelled"
                   + (f" and {names} {'goes' if len(waiting) == 1 else 'go'} on without it." if waiting else ".")}))
    return out


def handle(pc, routing, agents, projects, coordinator, run):
    """What to do about one run that ran out of quota: (issue id, patch) pairs, in order."""
    names = {a["id"]: a["name"] for a in agents.values()}
    writer = names.get(run["agentId"], "Its agent")
    issue = pc.call("GET", f"/api/issues/{run['issueId']}")
    if issue.get("assigneeAgentId") != run["agentId"] or issue.get("status") in ("done", "cancelled"):
        return [], f"{issue.get('identifier')}: already moved on"
    if (issue.get("kvLabels") or {}).get("directions"):
        return directions(pc, issue, writer), f"{issue.get('identifier')}: directions cancelled"
    patch, what = move(issue, routing, agents, projects, coordinator, writer)
    return [(issue["id"], patch)], what


def move(issue, routing, agents, projects, coordinator, writer):
    """The patch that moves an issue to its class's next lane, or says why it stays."""
    ran_out = f"{writer} ran out of its plan's allowance partway through this issue"
    if (issue.get("kvLabels") or {}).get("eval"):
        return {"comment": f"{ran_out}. It's a lane eval run, so it stays on this lane: "
                           "running out is part of what the evaluator scores."}, \
            f"{issue.get('identifier')}: an eval run, left on its lane"
    name = (issue.get("kvLabels") or {}).get("class")
    if name not in routing["classes"]:
        why = "no class" if not name else f"the class {name}, which the routing table doesn't have"
        return {"assigneeAgentId": coordinator["id"], "assigneeAdapterOverrides": None, "status": "todo",
                "comment": f"{ran_out}, and it has {why}, so the next lane isn't clear. "
                           "Back to the coordinator to give it one class and route it again."}, \
            f"{issue.get('identifier')}: to the coordinator ({why})"
    cls = routing["classes"][name]
    lanes = cls["lanes"]
    at = next((i for i, lane in enumerate(lanes) if lane["agent"] == writer), None)
    if at is None:
        return {"assigneeAgentId": coordinator["id"], "assigneeAdapterOverrides": None, "status": "todo",
                "comment": f"{ran_out}, and {writer} isn't one of {name}'s lanes. "
                           "Back to the coordinator to route it again."}, \
            f"{issue.get('identifier')}: to the coordinator ({writer} isn't a {name} lane)"
    usable = [lane for lane in lanes[at + 1:]
              if lane["agent"] in agents and agents[lane["agent"]].get("status") not in ("paused", "terminated")]
    if not usable:
        return {"comment": f"{ran_out}. It's the last lane for {name} that can take it, "
                           "so the issue waits here until that plan resets."}, \
            f"{issue.get('identifier')}: last lane, waits"
    lane = usable[0]
    patch = {"assigneeAgentId": agents[lane["agent"]]["id"], "assigneeAdapterOverrides": lane["override"],
             "status": "todo"}
    if lane["harness"] and not issue.get("projectId"):
        project = projects.get(cls.get("repo"))
        if project is None:
            return {"assigneeAgentId": coordinator["id"], "assigneeAdapterOverrides": None, "status": "todo",
                    "comment": f"{ran_out}. {lane['agent']} is next for {name}, but it needs the issue in its "
                               "repo's project, and this one has none. Back to the coordinator to route it."}, \
                f"{issue.get('identifier')}: to the coordinator (no project)"
        patch["projectId"] = project["id"]
    reviewer = routing["reviewers"].get(lane["agent"])
    if cls["review"] and issue.get("executionPolicy") and reviewer in agents:
        design = cls.get("design")
        keep = [agents[design]["id"]] if design in agents else []
        patch["executionPolicy"] = with_reviewer(issue["executionPolicy"], agents[reviewer]["id"], keep)
    effort = effort_of(lane["override"])
    patch["comment"] = (f"{ran_out}, so it moves to {lane['agent']}, the next lane for {name}"
                        + (f", at {effort} effort" if effort else "")
                        + (f", with {reviewer} reviewing" if "executionPolicy" in patch else "")
                        + ". The work so far stays on the issue and its branch.")
    return patch, f"{issue.get('identifier')}: {writer} -> {lane['agent']}"


def main():
    key = (pathlib.Path(os.environ["CREDENTIALS_DIRECTORY"]) / "paperclip-key").read_text().strip()
    pc = Paperclip(os.environ["PAPERCLIP_URL"], key)
    routing = json.loads(pathlib.Path(os.environ["ROUTING"]).read_text())
    state_file = pathlib.Path(os.environ["STATE_DIRECTORY"]) / "handled.json"
    handled = json.loads(state_file.read_text()) if state_file.exists() else []

    me = pc.call("GET", "/api/agents/me")
    cid = me["companyId"]
    agents = {a["name"]: a for a in pc.call("GET", f"/api/companies/{cid}/agents")}
    coordinator = me
    projects = {p["name"]: p for p in pc.call("GET", f"/api/companies/{cid}/projects")}
    now = datetime.datetime.now(datetime.timezone.utc)
    runs = [r for r in pc.call("GET", f"/api/companies/{cid}/heartbeat-runs?limit=100")
            if r.get("status") == "failed" and r.get("errorCode") == QUOTA and r.get("issueId")
            and r["id"] not in handled and r.get("finishedAt") and now - parse(r["finishedAt"]) < WINDOW]
    failed = 0
    for run in sorted(runs, key=lambda r: r["finishedAt"]):
        try:
            patches, what = handle(pc, routing, agents, projects, coordinator, run)
            for issue_id, patch in patches:
                pc.call("PATCH", f"/api/issues/{issue_id}", patch)
            print(what)
            handled.append(run["id"])
        except RuntimeError as err:
            # Left for the next pass.
            failed += 1
            print(f"run {run['id']}: {err}", file=sys.stderr)
    state_file.write_text(json.dumps(handled[-KEEP:]))
    if not runs:
        print("no runs out of quota")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
