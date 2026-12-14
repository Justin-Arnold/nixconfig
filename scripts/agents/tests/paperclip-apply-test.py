#!/usr/bin/env python3
"""Runs paperclip-apply.py against a fake Paperclip.

The fake keeps the rules the script depends on in Paperclip 2026.1207.0:
board keys from the CLI sign-in, adapterConfig merged over what's stored with
secrets redacted on the way out, runtimeConfig replaced whole, labels that
can't be changed, hires that wait for approval when the company says so, and
routines whose variables are rebuilt from the {{placeholders}} in their title
and description, and webhook triggers whose secret shows only when it's made
or rotated. SSH environments take their private key only when they're made
and keep it as a secret reference, and merge a config patch over what's
stored; an agent's instructions file changes only from the revision it was
read at. A fake sops keeps SOPS values in a JSON file.
It checks a dry run changes nothing, --apply makes exactly the expected
changes, and a second run finds nothing to do. For webhook triggers it checks
the URL and secret land in SOPS and are never printed, a trigger SOPS lost
gets a new secret, and the spec can't ask for anything but bearer.

usage: paperclip-apply-test.py <paperclip-apply.py>
"""
import copy
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCRIPT = sys.argv[1]
CID = "c0000000-0000-4000-8000-000000000001"
KEY = "pcp_board_" + "ab" * 24

PATHS = {
    "/api/cli-auth/challenges": ["post"],
    "/api/cli-auth/challenges/{id}": ["get"],
    "/api/cli-auth/revoke-current": ["post"],
    "/api/companies": ["get", "post"],
    "/api/companies/{companyId}": ["get", "patch", "delete"],
    "/api/companies/{companyId}/labels": ["get", "post"],
    "/api/companies/{companyId}/secrets": ["get", "post"],
    "/api/companies/{companyId}/agents": ["get", "post"],
    "/api/companies/{companyId}/agent-hires": ["post"],
    "/api/agents/{id}": ["get", "patch", "delete"],
    "/api/agents/{id}/permissions": ["patch"],
    "/api/agents/{id}/approve": ["post"],
    "/api/companies/{companyId}/routines": ["get", "post"],
    "/api/routines/{id}": ["get", "patch"],
    "/api/routines/{id}/triggers": ["post"],
    "/api/routine-triggers/{id}": ["patch", "delete"],
    "/api/routine-triggers/{id}/rotate-secret": ["post"],
    "/api/instance/settings/experimental": ["get", "patch"],
    "/api/companies/{companyId}/environments": ["get", "post"],
    "/api/environments/{id}": ["get", "patch"],
    "/api/companies/{companyId}/projects": ["get", "post"],
    "/api/projects/{id}": ["get", "patch"],
    "/api/projects/{id}/workspaces": ["get", "post"],
    "/api/agents/{id}/instructions-bundle/file": ["get", "put"],
}
PRIVATE_KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\nfake-claude-key\n-----END OPENSSH PRIVATE KEY-----\n"
HOST_KEY = "10.0.0.153 ssh-ed25519 AAAAhost"


def ssh_config(user):
    return {"host": "10.0.0.153", "port": 22, "username": user, "remoteWorkspacePath": "/home/agent-codex/paperclip"
            if user != "agent-claude" else "/home/agent-claude/paperclip", "knownHosts": HOST_KEY,
            "strictHostKeyChecking": True, "useHostAuth": True}
TRIGGER_FIELDS = ("id", "kind", "label", "enabled", "cronExpression", "timezone")

# Built into Paperclip's routine templates, so never variables.
BUILTIN = {"date", "timestamp", "workspaceBranch"}
VARIABLE = {"label": None, "type": "text", "defaultValue": None, "required": True, "options": []}


def rebuild(title, description, declared):
    """packages/shared/src/routine-variables.ts: one variable per placeholder, declared ones kept."""
    names = []
    for name in re.findall(r"\{\{\s*([A-Za-z][A-Za-z0-9_]*)\s*\}\}", f"{title}\n{description or ''}"):
        if name not in BUILTIN and name not in names:
            names.append(name)
    by_name = {v["name"]: v for v in declared or []}
    return [{**VARIABLE, **by_name.get(name, {}), "name": name} for name in names]


def routine_row(r):
    return {k: v for k, v in r.items()}


# server/src/redaction.ts: a key is secret when its name ends in one of these.
SECRET_KEY = re.compile(
    r"^(?:[A-Za-z0-9_-]*(?:api[-_]?key|access[-_]?token|auth(?:_?token)?|token|authorization(?:[-_]?code)?|bearer"
    r"|secrets?|passwd|passwords?|credentials?|jwt|private[-_]?key|cookie|connectionstring|browser[-_]?code"
    r"|login[-_]?url)(?:[-_]?(?:value|header|prod(?:uction)?|dev(?:elopment)?|test|staging|primary|secondary))*)"
    r"(?:_plain|_ref)?$", re.I)


def redact(record):
    out = {}
    for k, v in record.items():
        if isinstance(v, dict) and v.get("type") == "secret_ref":
            out[k] = v
        elif SECRET_KEY.match(k):
            out[k] = "***REDACTED***"
        elif isinstance(v, dict):
            out[k] = redact(v)
        else:
            out[k] = v
    return out


def hermes(port, secret):
    return {"apiBaseUrl": f"http://127.0.0.1:{port}", "apiKey": {"type": "secret_ref", "secretId": secret, "version": "latest"}}


def initial_state():
    return {
        "company": {"id": CID, "name": "Lab", "issuePrefix": "LAB", "requireBoardApprovalForNewAgents": False},
        "labels": [
            {"id": "l1", "name": "change", "color": "#000000"},
            {"id": "l2", "name": "bug", "color": "#00ff00"},
        ],
        "secrets": [
            {"id": "s1", "name": "coordinator-api-key"},
            {"id": "s2", "name": "engineer-api-key"},
            {"id": "s3", "name": "researcher-api-key"},
            {"id": "s4", "name": "reviewer-api-key"},
        ],
        "agents": [
            {"id": "a1", "name": "Coordinator", "role": "ceo", "reportsTo": None, "status": "idle",
             "adapterType": "hermes_gateway", "adapterConfig": {**hermes(8642, "s1"), "sessionKeyStrategy": "issue"},
             "runtimeConfig": {"heartbeat": {"enabled": False}}, "permissions": {"canCreateAgents": False}},
            # Drift: role, manager, session strategy, a timer, may create agents.
            {"id": "a2", "name": "Engineer", "role": "general", "reportsTo": None, "status": "idle",
             "adapterType": "hermes_gateway", "adapterConfig": hermes(8643, "s2"),
             "runtimeConfig": {"heartbeat": {"enabled": True, "intervalSec": 3600, "maxConcurrentRuns": 2}, "keep": 1},
             "permissions": {"canCreateAgents": True}},
            {"id": "a3", "name": "Researcher", "role": "researcher", "reportsTo": "a1", "status": "idle",
             "adapterType": "hermes_gateway", "adapterConfig": {**hermes(8644, "s3"), "sessionKeyStrategy": "issue"},
             "runtimeConfig": {}, "permissions": {}},
            # The concierge's settings hold its gateway token, so they're only reported.
            {"id": "a4", "name": "Concierge", "role": "general", "reportsTo": "a1", "status": "idle",
             "adapterType": "openclaw_gateway",
             "adapterConfig": {"url": "wss://old.example", "headers": {"x-openclaw-token": "real-token"}},
             "runtimeConfig": {}, "permissions": {}},
            {"id": "a5", "name": "Old", "role": "general", "reportsTo": None, "status": "terminated",
             "adapterType": "process", "adapterConfig": {}, "runtimeConfig": {}, "permissions": {}},
            {"id": "a6", "name": "Scratch", "role": "general", "reportsTo": None, "status": "idle",
             "adapterType": "process", "adapterConfig": {}, "runtimeConfig": {}, "permissions": {}},
            # A harness agent on an old model, in no environment, with old instructions.
            {"id": "a7", "name": "Codex", "role": "engineer", "reportsTo": "a1", "status": "idle",
             "adapterType": "codex_local", "defaultEnvironmentId": None,
             "adapterConfig": {"engine": "cli", "model": "gpt-6.1-sol", "modelReasoningEffort": "high", "command": "codex"},
             "runtimeConfig": {"heartbeat": {"enabled": False, "wakeOnDemand": True, "maxConcurrentRuns": 1}},
             "permissions": {"canCreateAgents": False}},
        ],
        "instructions": {"a7": {"content": "Old instructions.\n", "revision": "rv1"}},
        "experimental": {"enableEnvironments": False, "enableIsolatedWorkspaces": True, "enableNativeRunner": True},
        "environments": [
            {"id": "e1", "name": "Local", "driver": "local", "description": None, "config": {}},
            # Logs in as the wrong user.
            {"id": "e2", "name": "workbench-codex", "driver": "ssh", "description": "Codex on workbench.",
             "config": {**ssh_config("agent-old"), "privateKeySecretRef": {"type": "secret_ref", "secretId": "es2"}}},
        ],
        "projects": [
            {"id": "p1", "name": "Lab cleanup", "description": None, "status": "planned",
             "executionWorkspacePolicy": None, "workspaces": []},
        ],
        "routines": [
            {"id": "r1", "title": "Lab health review {{date}}", "description": "Old instructions.", "assigneeAgentId": "a1",
             "priority": "low", "status": "active", "concurrencyPolicy": "coalesce_if_active",
             "catchUpPolicy": "skip_missed", "variables": []},
            {"id": "r2", "title": "Scratch routine", "description": None, "assigneeAgentId": "a3", "priority": "medium",
             "status": "paused", "concurrencyPolicy": "coalesce_if_active", "catchUpPolicy": "skip_missed",
             "variables": []},
            {"id": "r3", "title": "Gone", "description": None, "assigneeAgentId": "a3", "priority": "medium",
             "status": "archived", "concurrencyPolicy": "coalesce_if_active", "catchUpPolicy": "skip_missed",
             "variables": []},
        ],
        "triggers": [
            {"id": "t1", "routineId": "r1", "kind": "schedule", "label": "every morning", "enabled": True,
             "cronExpression": "0 6 * * *", "timezone": "UTC"},
            {"id": "t2", "routineId": "r1", "kind": "webhook", "label": "old hook", "enabled": True,
             "cronExpression": None, "timezone": None, "publicId": "0" * 24, "signingMode": "none"},
        ],
    }


DESCRIPTIONS = {
    "routines/health.md": "Check the lab on {{date}}.\n",
    "routines/review.md": "Review pull request {{number}} in {{repo}}.\n",
    "routines/fix-ci.md": "Fix CI on {{repo}}#{{number}}.\n",
    "harness/agent.md": "Work only on your issue.\n",
    "writing.md": "Lead with the outcome.\n",
    "agents.yaml": "",
}
AGENTS_MD = "Work only on your issue.\n\n## Writing\n\nLead with the outcome.\n"
HARNESS = {"runner": "legacy", "reportsTo": "Coordinator", "role": "engineer",
           "instructions": [{"file": "harness/agent.md"}, {"heading": "Writing", "file": "writing.md"}],
           "heartbeat": {"enabled": False, "wakeOnDemand": True, "maxConcurrentRuns": 1}, "canCreateAgents": False}


SPEC = {
    "company": {"issuePrefix": "LAB", "requireBoardApprovalForNewAgents": True},
    "instance": {"experimental": {"enableEnvironments": True, "enableIsolatedWorkspaces": True}},
    "labels": [{"name": "change", "color": "#d97706"}, {"name": "sensitive", "color": "#dc2626"}],
    "environments": [
        {"name": "workbench-claude", "description": "Claude Code on workbench.", "config": ssh_config("agent-claude"),
         "privateKey": {"sopsFile": "agents.yaml", "path": "paperclip/environments/claude/ssh-key"}},
        # Its key isn't in SOPS, and doesn't need to be: it already exists.
        {"name": "workbench-codex", "description": "Codex on workbench.", "config": ssh_config("agent-codex"),
         "privateKey": {"sopsFile": "agents.yaml", "path": "paperclip/environments/codex/ssh-key"}},
    ],
    "projects": [
        {"name": "nixconfig", "description": "The flake.", "status": "in_progress",
         "workspace": {"name": "nixconfig", "sourceType": "git_repo", "repoUrl": "https://github.com/example/nixconfig",
                       "defaultRef": "master"},
         "executionWorkspacePolicy": {"enabled": True, "defaultMode": "isolated_workspace",
                                      "workspaceStrategy": {"type": "git_worktree", "baseRef": "master",
                                                            "branchTemplate": "agent/paperclip/{{issue.identifier}}-{{slug}}"}}},
    ],
    "agents": [
        {"name": "Coordinator", "role": "ceo", "reportsTo": None, "adapterType": "hermes_gateway",
         "adapterConfig": {"apiBaseUrl": "http://127.0.0.1:8642", "sessionKeyStrategy": "issue"},
         "heartbeat": {"enabled": False, "wakeOnDemand": True}, "canCreateAgents": False},
        {"name": "Engineer", "role": "engineer", "reportsTo": "Coordinator", "adapterType": "hermes_gateway",
         "adapterConfig": {"apiBaseUrl": "http://127.0.0.1:8643", "sessionKeyStrategy": "issue"},
         "heartbeat": {"enabled": False, "wakeOnDemand": True}, "canCreateAgents": False},
        {"name": "Researcher", "role": "researcher", "reportsTo": "Coordinator", "adapterType": "hermes_gateway",
         "adapterConfig": {"apiBaseUrl": "http://127.0.0.1:8644", "sessionKeyStrategy": "issue"},
         "apiKeySecret": "researcher-api-key", "canCreateAgents": False},
        {"name": "Concierge", "role": "general", "reportsTo": "Coordinator", "adapterType": "openclaw_gateway",
         "adapterConfig": {"url": "wss://openclaw.servicestack.xyz"},
         "heartbeat": {"enabled": False, "wakeOnDemand": True}, "canCreateAgents": False},
        {"name": "Reviewer", "role": "qa", "title": "Reviews pull requests", "reportsTo": "Coordinator",
         "adapterType": "hermes_gateway", "apiKeySecret": "reviewer-api-key",
         "adapterConfig": {"apiBaseUrl": "http://127.0.0.1:8645", "sessionKeyStrategy": "issue"},
         "heartbeat": {"enabled": False, "wakeOnDemand": True}, "canCreateAgents": False},
        {"name": "Watcher", "role": "general", "reportsTo": "Coordinator", "adapterType": "hermes_gateway",
         "apiKeySecret": "no-such-secret", "adapterConfig": {"apiBaseUrl": "http://127.0.0.1:8646"}},
        {"name": "Claude Code", "adapterType": "claude_local", "environment": "workbench-claude", **HARNESS,
         "adapterConfig": {"engine": "cli", "model": "claude-opus-5-5", "effort": "high", "dangerouslySkipPermissions": True}},
        {"name": "Codex", "adapterType": "codex_local", "environment": "workbench-codex", **HARNESS,
         "adapterConfig": {"engine": "cli", "model": "gpt-6.3-astra", "modelReasoningEffort": "high",
                           "env": {"CODEX_HOME": "/paperclip/agent-codex/.codex"}}},
    ],
    "routines": [
        {"title": "Lab health review {{date}}", "assignee": "Researcher", "descriptionFile": "routines/health.md",
         "priority": "medium", "concurrencyPolicy": "skip_if_active", "catchUpPolicy": "skip_missed",
         "triggers": [{"label": "every morning", "kind": "schedule", "cronExpression": "0 7 * * *",
                       "timezone": "America/New_York"}]},
        # Its assignee is hired in the same run.
        {"title": "Review {{repo}}#{{number}}", "assignee": "Reviewer", "descriptionFile": "routines/review.md",
         "priority": "medium", "concurrencyPolicy": "always_enqueue", "catchUpPolicy": "skip_missed",
         "variables": [{"name": "repo", "label": "Repository", "type": "select", "options": ["nixconfig", "agent-scratch"]},
                       {"name": "number", "label": "Pull request", "type": "number"}],
         "triggers": []},
        {"title": "Fix CI on {{repo}}#{{number}}", "assignee": "Engineer", "descriptionFile": "routines/fix-ci.md",
         "priority": "high", "concurrencyPolicy": "coalesce_if_active", "catchUpPolicy": "skip_missed",
         "variables": [{"name": "repo", "label": "Repository", "type": "select", "options": ["nixconfig"]},
                       {"name": "number", "label": "Pull request", "type": "number"}],
         "triggers": [{"label": "n8n", "kind": "webhook", "signingMode": "bearer",
                       "secretsTo": "paperclip-triggers/fix-ci", "watchOpen": True}]},
    ],
    "webhookTriggers": {"sopsFile": "automation.yaml", "baseUrl": "https://triggers.example"},
}


class Fake:
    def __init__(self):
        self.state = initial_state()
        self.writes = []
        self.keys = set()
        self.challenges = {}
        self.hook_secrets = {}
        self.made = 0
        self.secret_values = {}
        self.lock = threading.Lock()

    def material(self, trigger):
        self.made += 1
        secret = f"whsec_{self.made:02d}" + "cd" * 20
        self.hook_secrets[trigger["id"]] = secret
        return {"webhookUrl": f"https://paperclip.example/api/routine-triggers/public/{trigger['publicId']}/fire",
                "webhookSecret": secret}

    def redact(self, agent):
        out = copy.deepcopy(agent)
        out["adapterConfig"] = redact(out["adapterConfig"])
        if isinstance(out["adapterConfig"].get("env"), dict):
            out["adapterConfig"]["env"] = {k: {"type": "plain", "value": "***REDACTED***"}
                                           for k in out["adapterConfig"]["env"]}
        return out

    def agent(self, aid):
        return next(a for a in self.state["agents"] if a["id"] == aid)

    def handle(self, method, path, query, body, auth):
        if path == "/api/openapi.json":
            return 200, {"paths": {p: {m: {} for m in ms} for p, ms in PATHS.items()}}
        if method == "POST" and path == "/api/cli-auth/challenges":
            assert body["requestedAccess"] == "board", body
            self.challenges["ch1"] = {"secret": "chs", "polls": 0}
            return 201, {"id": "ch1", "token": "chs", "boardApiToken": KEY, "approvalPath": "/cli-auth/ch1?token=chs",
                         "approvalUrl": None, "pollPath": "/cli-auth/challenges/ch1"}
        m = re.fullmatch(r"/api/cli-auth/challenges/(\w+)", path)
        if method == "GET" and m:
            ch = self.challenges[m[1]]
            assert query.get("token") == [ch["secret"]], query
            ch["polls"] += 1
            if ch["polls"] < 2:
                return 200, {"status": "pending"}
            self.keys.add(KEY)
            return 200, {"status": "approved"}

        if auth not in self.keys:
            return 401, {"error": "Board authentication required"}
        if method == "POST" and path == "/api/cli-auth/revoke-current":
            self.keys.discard(auth)
            return 200, {"revoked": True}

        if method != "GET":
            self.writes.append((method, path, body))
        company = self.state["company"]
        if method == "GET" and path == "/api/companies":
            return 200, [{k: company[k] for k in ("id", "name", "issuePrefix")}]
        if path == f"/api/companies/{CID}":
            if method == "PATCH":
                company.update(body)
            return 200, company
        if path == f"/api/companies/{CID}/labels":
            if method == "POST":
                label = {"id": f"l{len(self.state['labels']) + 1}", **body}
                self.state["labels"].append(label)
                return 201, label
            return 200, self.state["labels"]
        if path == f"/api/companies/{CID}/secrets":
            if method == "POST":
                assert body.get("value"), body
                secret = {"id": f"s{len(self.state['secrets']) + 1}", "name": body["name"]}
                self.secret_values[body["name"]] = body["value"]
                self.state["secrets"].append(secret)
                return 201, secret
            return 200, self.state["secrets"]
        if method == "GET" and path == f"/api/companies/{CID}/agents":
            return 200, [self.redact(a) for a in self.state["agents"]]
        if method == "POST" and path == f"/api/companies/{CID}/agent-hires":
            agent = {"id": f"a{len(self.state['agents']) + 1}", "status": "pending_approval" if company["requireBoardApprovalForNewAgents"] else "idle", **body}
            bundle = agent.pop("instructionsBundle", None)
            if agent["adapterType"].endswith("_local"):
                assert agent.pop("runner") == "legacy", body
                assert agent["defaultEnvironmentId"] in [e["id"] for e in self.state["environments"]], body
                assert bundle["entryFile"] == "AGENTS.md" and set(bundle["files"]) == {"AGENTS.md"}, bundle
                self.state["instructions"][agent["id"]] = {"content": bundle["files"]["AGENTS.md"], "revision": "rv-hire"}
            self.state["agents"].append(agent)
            return 201, {"agent": self.redact(agent), "approval": {"id": "ap1"}}
        m = re.fullmatch(r"/api/agents/(\w+)/instructions-bundle/file", path)
        if m:
            current = self.state["instructions"].get(m[1])
            if method == "GET":
                assert query.get("path") == ["AGENTS.md"], query
                if current is None:
                    return 404, {"error": "Agent file not found"}
                return 200, {"path": "AGENTS.md", "content": current["content"], "revision": {"id": current["revision"]}}
            assert body["path"] == "AGENTS.md", body
            assert body["baseRevisionId"] == (current or {}).get("revision"), "stale baseRevisionId"
            self.made += 1
            self.state["instructions"][m[1]] = {"content": body["content"], "revision": f"rv{self.made + 1}"}
            return 200, {"path": "AGENTS.md", "content": body["content"]}

        if path == "/api/instance/settings/experimental":
            if method == "PATCH":
                self.state["experimental"].update(body)
            return 200, self.state["experimental"]
        environments = self.state["environments"]
        if path == f"/api/companies/{CID}/environments":
            if method == "POST":
                assert set(body) <= {"name", "description", "driver", "config"} and body["driver"] == "ssh", body
                config = dict(body["config"])
                assert config.pop("privateKey").strip() == PRIVATE_KEY.strip(), "not the key from SOPS"
                env = {"id": f"e{len(environments) + 1}", **body,
                       "config": {**config, "privateKeySecretRef": {"type": "secret_ref", "secretId": "es-new"}}}
                environments.append(env)
                return 201, env
            return 200, environments
        m = re.fullmatch(r"/api/environments/(\w+)", path)
        if m and method == "PATCH":
            env = next(e for e in environments if e["id"] == m[1])
            assert "privateKey" not in body.get("config", {}) and set(body) <= {"config", "description"}, body
            env["config"] = {**env["config"], **body.get("config", {})}
            if "description" in body:
                env["description"] = body["description"]
            return 200, env
        projects = self.state["projects"]
        if path == f"/api/companies/{CID}/projects":
            if method == "POST":
                workspace = body.pop("workspace", None)
                project = {"id": f"p{len(projects) + 1}", **body, "workspaces": []}
                if project.get("executionWorkspacePolicy"):
                    # Paperclip fills in what the policy leaves out.
                    project["executionWorkspacePolicy"] = {"sharedWorkspaceConcurrency": "auto",
                                                           **project["executionWorkspacePolicy"]}
                if workspace:
                    project["workspaces"].append({"id": "w1", "cwd": None, **workspace})
                projects.append(project)
                return 201, project
            return 200, projects
        m = re.fullmatch(r"/api/projects/(\w+)", path)
        if m and method == "PATCH":
            project = next(p for p in projects if p["id"] == m[1])
            project.update(body)
            return 200, project
        m = re.fullmatch(r"/api/agents/(\w+)(/permissions|/approve)?", path)
        if m:
            agent = self.agent(m[1])
            if m[2] == "/approve":
                assert agent["status"] == "pending_approval"
                agent["status"] = "idle"
            elif m[2] == "/permissions":
                assert set(body) == {"canCreateAgents", "canAssignTasks"}, body
                agent["permissions"] = {**agent["permissions"], "canCreateAgents": body["canCreateAgents"]}
            else:
                assert "REDACTED" not in json.dumps(body), body
                if "adapterConfig" in body:
                    agent["adapterConfig"] = {**agent["adapterConfig"], **body["adapterConfig"]}
                for k, v in body.items():
                    if k != "adapterConfig":
                        agent[k] = v
            return 200, self.redact(agent)

        routines = self.state["routines"]
        triggers = self.state["triggers"]
        if path == f"/api/companies/{CID}/routines":
            if method == "POST":
                assert set(body) <= {"title", "description", "assigneeAgentId", "status", "variables", "priority",
                                     "concurrencyPolicy", "catchUpPolicy"}, body
                routine = {"id": f"r{len(routines) + 1}", "priority": "medium", "concurrencyPolicy": "coalesce_if_active",
                           "catchUpPolicy": "skip_missed", **body}
                # Without an assignee Paperclip saves an active routine as paused.
                if not routine.get("assigneeAgentId"):
                    routine["status"] = "paused"
                routine["variables"] = rebuild(routine["title"], routine.get("description"), body.get("variables"))
                routines.append(routine)
                return 201, routine
            # The list leaves out a webhook's publicId and signing mode.
            return 200, [{**r, "triggers": [{k: t[k] for k in TRIGGER_FIELDS}
                                            for t in triggers if t["routineId"] == r["id"]]} for r in routines]
        m = re.fullmatch(r"/api/routines/(\w+)(/triggers)?", path)
        if m:
            routine = next(r for r in routines if r["id"] == m[1])
            if m[2]:
                assert method == "POST", method
                assert body["kind"] != "webhook" or body.get("signingMode") == "bearer", body
                trigger = {"id": f"t{len(triggers) + 1}", "routineId": routine["id"], "cronExpression": None,
                           "timezone": None, "publicId": None, "signingMode": None, **body}
                material = None
                if body["kind"] == "webhook":
                    trigger["publicId"] = f"{len(triggers) + 1:024x}"
                    material = self.material(trigger)
                triggers.append(trigger)
                return 201, {"trigger": trigger, "secretMaterial": material, "revision": {"id": "rev"}}
            if method == "PATCH":
                assert routine["status"] != "archived"
                routine.update(body)
                routine["variables"] = rebuild(routine["title"], routine.get("description"),
                                               body.get("variables", routine["variables"]))
                return 200, routine
            return 200, {**routine, "triggers": [t for t in triggers if t["routineId"] == routine["id"]]}
        m = re.fullmatch(r"/api/routine-triggers/(\w+)/rotate-secret", path)
        if m and method == "POST":
            trigger = next(t for t in triggers if t["id"] == m[1])
            assert trigger["kind"] == "webhook" and body == {}, body
            return 200, {"trigger": trigger, "secretMaterial": self.material(trigger), "revision": {"id": "rev"}}
        m = re.fullmatch(r"/api/routine-triggers/(\w+)", path)
        if m and method == "PATCH":
            trigger = next(t for t in triggers if t["id"] == m[1])
            assert set(body) <= {"enabled", "cronExpression", "timezone", "label"}, body
            trigger.update(body)
            return 200, trigger
        return 404, {"error": f"no route {method} {path}"}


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
                    status, out = 500, {"error": f"fake refused: {err}"}
            if status == 204:
                self.send_response(204)
                self.end_headers()
                return
            data = json.dumps(out).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PATCH = do_PUT = respond

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


TMP = pathlib.Path(tempfile.mkdtemp())
SOPS_VALUES = TMP / "sops-values.json"
SOPS_VALUES.write_text("{}")  # the spec's SOPS file is added once spec_path exists
(TMP / "bin").mkdir()
# sops decrypt --extract '["a"]["b"]' <file> and sops set --value-stdin <file> '["a"]["b"]', on a JSON file.
(TMP / "bin" / "sops").write_text(f"""#!{sys.executable}
import json, re, sys
values = json.load(open({str(SOPS_VALUES)!r}))
args = sys.argv[1:]
if args[:1] == ["decrypt"] and len(args) == 2:
    if args[1] not in values:
        sys.exit("Failed to get the data key required to decrypt the SOPS file.")
    print(json.dumps(values[args[1]]))
elif args[:2] == ["decrypt", "--extract"]:
    path, file = re.findall(r'\\["([^"]+)"\\]', args[2]), args[3]
    node = values.get(file, {{}})
    for part in path:
        if not isinstance(node, dict) or part not in node:
            sys.exit(f"error truncating tree: component {{part!r}} not found")
        node = node[part]
    print(node if isinstance(node, str) else json.dumps(node))
elif args[:2] == ["set", "--value-stdin"]:
    file, path = args[2], re.findall(r'\\["([^"]+)"\\]', args[3])
    node = values.setdefault(file, {{}})
    for part in path[:-1]:
        node = node.setdefault(part, {{}})
    node[path[-1]] = json.loads(sys.stdin.read())
    json.dump(values, open({str(SOPS_VALUES)!r}, "w"))
else:
    sys.exit(f"fake sops doesn't know {{args}}")
""")
(TMP / "bin" / "sops").chmod(0o755)
OUTPUTS = []


def sops_values():
    return json.loads(SOPS_VALUES.read_text())


def run(url, spec_path, *extra, ok=True, github=None):
    env = {k: v for k, v in os.environ.items() if k not in ("PAPERCLIP_BOARD_KEY", "GH_TOKEN", "GITHUB_API_URL")}
    env["PATH"] = f"{TMP / 'bin'}:{env.get('PATH', '')}"
    if github:
        env.update(GITHUB_API_URL=github, GH_TOKEN=JUSTIN_TOKEN)
    proc = subprocess.run([sys.executable, "-I", SCRIPT, "--url", url, "--spec", spec_path, *extra],
                          capture_output=True, text=True, env=env, timeout=60)
    print(proc.stdout + proc.stderr)
    OUTPUTS.append(proc.stdout + proc.stderr)
    if ok and proc.returncode != 0:
        sys.exit(f"FAIL: exit {proc.returncode}")
    return proc if not ok else proc.stdout


failures = []


def check(what, ok):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


fake = Fake()
server = serve(fake)
url = f"http://127.0.0.1:{server.server_address[1]}"
# Resolved, as the script resolves the SOPS file (macOS puts temp dirs behind a symlink).
spec_path = pathlib.Path(tempfile.mkdtemp()).resolve() / "spec.json"
spec_path.write_text(json.dumps(SPEC))
for name, text in DESCRIPTIONS.items():
    (spec_path.parent / name).parent.mkdir(exist_ok=True)
    (spec_path.parent / name).write_text(text)
SEEDED = {str(spec_path.parent / "automation.yaml"): {"n8n": {"api-key": "x"}},
          str(spec_path.parent / "agents.yaml"): {"paperclip": {"environments": {"claude": {"ssh-key": PRIVATE_KEY}}}}}
SOPS_VALUES.write_text(json.dumps(SEEDED))

out = run(url, str(spec_path))
check("dry run writes nothing", fake.writes == [])
check("dry run revokes its sign-in key", not fake.keys)
check("dry run reports the company setting", "~ company Lab: requireBoardApprovalForNewAgents false -> true" in out)
check("dry run reports the label colour it can't change", "! label change is #000000" in out)
check("dry run reports labels and agents only in Paperclip", "? label bug" in out and "? agent Scratch" in out)
check("terminated agents are ignored", "Old" not in out)
check("dry run plans the hire", "+ agent Reviewer (qa, http://127.0.0.1:8645, key from secret reviewer-api-key" in out)
check("an agent without its secret isn't hired", "! agent Watcher is missing and can't be hired" in out)
check("the concierge's adapter drift is only reported", "! agent Concierge: url is wss://old.example" in out)
check("an agent's secret is checked by name", "= agent Researcher (key from secret researcher-api-key)" in out)
check("dry run plans the routine drift", "~ routine Lab health review {{date}}: description, assignee Coordinator -> "
      "Researcher, priority low -> medium, concurrencyPolicy coalesce_if_active -> skip_if_active, trigger every "
      "morning cronExpression 0 6 * * * -> 0 7 * * *, trigger every morning timezone UTC -> America/New_York" in out)
check("dry run plans the new routine", "+ routine Review {{repo}}#{{number}} (for Reviewer, no triggers)" in out)
check("dry run plans the routine with a webhook trigger",
      "+ routine Fix CI on {{repo}}#{{number}} (for Engineer, n8n: webhook, its URL, secret and routine's "
      "open-issues url to SOPS at paperclip-triggers/fix-ci)" in out)
check("dry run reports a webhook trigger only in Paperclip",
      "? routine Lab health review {{date}}: webhook trigger old hook exists only in Paperclip (left alone)" in out)
check("dry run reports routines only in Paperclip, but not archived ones",
      "? routine Scratch routine exists only in Paperclip" in out and "Gone" not in out)
check("dry run plans the instance setting", "~ instance settings: enableEnvironments false -> true" in out
      and "enableIsolatedWorkspaces" not in out)
check("dry run plans the new environment, naming where its key comes from",
      "+ environment workbench-claude (ssh agent-claude@10.0.0.153, key from paperclip/environments/claude/ssh-key)" in out)
check("dry run plans the environment's drift", "~ environment workbench-codex: username agent-old -> agent-codex" in out)
check("dry run reports an environment only in Paperclip", "? environment Local exists only in Paperclip" in out)
check("dry run plans the project", "+ project nixconfig on https://github.com/example/nixconfig" in out
      and "? project Lab cleanup exists only in Paperclip" in out)
check("dry run plans the harness hire",
      "+ agent Claude Code (engineer, claude_local claude-opus-5-5, in environment workbench-claude, reports to Coordinator)" in out)
check("dry run plans the harness agent's drift",
      "~ agent Codex: environment -> workbench-codex, model gpt-6.1-sol -> gpt-6.3-astra" in out
      and "~ agent Codex: instructions (AGENTS.md) differ from the spec's" in out)
check("dry run counts its changes", "14 change(s) pending" in out)
check("dry run writes nothing to SOPS", sops_values() == SEEDED)

out = run(url, str(spec_path), "--apply")
state = fake.state
eng = next(a for a in state["agents"] if a["name"] == "Engineer")
rev = next(a for a in state["agents"] if a["name"] == "Reviewer")
con = next(a for a in state["agents"] if a["name"] == "Concierge")
check("apply sets the company", state["company"]["requireBoardApprovalForNewAgents"] is True)
check("apply creates only the missing label", [l["name"] for l in state["labels"]] == ["change", "bug", "sensitive"])
check("apply fixes the engineer", eng["role"] == "engineer" and eng["reportsTo"] == "a1"
      and eng["adapterConfig"]["sessionKeyStrategy"] == "issue" and eng["permissions"]["canCreateAgents"] is False)
check("apply keeps the engineer's key and other runtime settings",
      eng["adapterConfig"]["apiKey"]["secretId"] == "s2" and eng["runtimeConfig"]["keep"] == 1
      and eng["runtimeConfig"]["heartbeat"] == {"enabled": False, "intervalSec": 3600, "maxConcurrentRuns": 2})
check("apply hires and approves the reviewer", rev["status"] == "idle" and rev["reportsTo"] == "a1"
      and rev["adapterConfig"]["apiKey"] == {"type": "secret_ref", "secretId": "s4", "version": "latest"}
      and rev["title"] == "Reviews pull requests" and rev["permissions"] == {"canCreateAgents": False})
check("apply leaves the concierge's adapter settings alone",
      con["adapterConfig"] == {"url": "wss://old.example", "headers": {"x-openclaw-token": "real-token"}})
check("apply never writes a secret value", "real-token" not in json.dumps(fake.writes) and "REDACTED" not in json.dumps(fake.writes))
check("apply revokes its sign-in key", not fake.keys)
health = next(r for r in state["routines"] if r["id"] == "r1")
review = next((r for r in state["routines"] if r["title"] == "Review {{repo}}#{{number}}"), {})
check("apply fixes the health routine", health["description"] == "Check the lab on {{date}}."
      and health["assigneeAgentId"] == "a3" and health["priority"] == "medium"
      and health["concurrencyPolicy"] == "skip_if_active")
check("apply fixes its schedule and leaves the webhook alone",
      [(t["id"], t["cronExpression"], t["timezone"]) for t in state["triggers"] if t["routineId"] == "r1"]
      == [("t1", "0 7 * * *", "America/New_York"), ("t2", None, None)])
check("apply creates the review routine for the reviewer it just hired",
      review.get("assigneeAgentId") == rev["id"] and review.get("status") == "active"
      and review.get("concurrencyPolicy") == "always_enqueue"
      and [(v["name"], v["type"], v["options"]) for v in review.get("variables", [])]
      == [("repo", "select", ["nixconfig", "agent-scratch"]), ("number", "number", [])])
claude_env = next((e for e in state["environments"] if e["name"] == "workbench-claude"), {})
codex_env = next(e for e in state["environments"] if e["name"] == "workbench-codex")
claude = next((a for a in state["agents"] if a["name"] == "Claude Code"), {})
codex = next(a for a in state["agents"] if a["name"] == "Codex")
nixconfig = next((p for p in state["projects"] if p["name"] == "nixconfig"), {})
check("apply turns on only the setting that was off",
      ("PATCH", "/api/instance/settings/experimental", {"enableEnvironments": True}) in fake.writes
      and state["experimental"]["enableNativeRunner"] is True)
check("apply makes the environment with the key from SOPS, kept as a secret",
      claude_env.get("config", {}).get("privateKeySecretRef") is not None
      and {k: claude_env["config"].get(k) for k in ssh_config("agent-claude")} == ssh_config("agent-claude"))
check("apply fixes the other environment and keeps its key",
      codex_env["config"]["username"] == "agent-codex" and codex_env["config"]["privateKeySecretRef"]["secretId"] == "es2")
check("apply makes the project with its repo as the primary workspace",
      nixconfig.get("status") == "in_progress" and nixconfig.get("executionWorkspacePolicy", {}).get("defaultMode")
      == "isolated_workspace" and [(w["repoUrl"], w["isPrimary"]) for w in nixconfig.get("workspaces", [])]
      == [("https://github.com/example/nixconfig", True)])
check("apply hires the harness agent in its environment with its instructions",
      claude.get("status") == "idle" and claude.get("adapterType") == "claude_local"
      and claude.get("defaultEnvironmentId") == claude_env.get("id")
      and claude.get("adapterConfig", {}).get("model") == "claude-opus-5-5"
      and claude.get("runtimeConfig", {}).get("heartbeat", {}).get("maxConcurrentRuns") == 1
      and state["instructions"].get(claude.get("id"), {}).get("content") == AGENTS_MD)
check("apply moves the other one to its model and environment, keeping its command",
      codex["adapterConfig"] == {"engine": "cli", "model": "gpt-6.3-astra", "modelReasoningEffort": "high", "command": "codex",
                                 "env": {"CODEX_HOME": "/paperclip/agent-codex/.codex"}}
      and codex["defaultEnvironmentId"] == "e2")
check("  ...and writes its instructions from the revision it read",
      state["instructions"]["a7"]["content"] == AGENTS_MD and state["instructions"]["a7"]["revision"] != "rv1")
check("no private key is ever printed", not any("fake-claude-key" in text for text in OUTPUTS))
check("apply leaves a paused routine paused and untouched",
      not any("/api/routines/r2" in path for _, path, _ in fake.writes)
      and next(r for r in state["routines"] if r["id"] == "r2")["status"] == "paused")

fix_ci = next((r for r in state["routines"] if r["title"] == "Fix CI on {{repo}}#{{number}}"), {})
hook = next((t for t in state["triggers"] if t["routineId"] == fix_ci.get("id")), {})
stored = sops_values().get(str(spec_path.parent / "automation.yaml"), {}).get("paperclip-triggers", {}).get("fix-ci", {})
check("apply makes the webhook trigger signed with bearer",
      hook.get("kind") == "webhook" and hook.get("signingMode") == "bearer" and hook.get("label") == "n8n")
check("  ...and writes its URL on the spec's base URL to SOPS",
      stored.get("url") == f"https://triggers.example/api/routine-triggers/public/{hook.get('publicId')}/fire")
check("  ...with its secret", stored.get("secret") == fake.hook_secrets.get(hook.get("id")))
OPEN_URL = (f"{url}/api/companies/{CID}/issues?originKind=routine_execution&originId={fix_ci.get('id')}"
            "&status=todo,in_progress")
check("  ...and, for watchOpen, the routine's open-issues url", stored.get("open", {}).get("url") == OPEN_URL)
check("  ...and says to make n8n's credential", "n8n-apply.py --apply makes n8n's credential" in out)

writes = len(fake.writes)
out = run(url, str(spec_path), "--apply")
check("a second run changes nothing", len(fake.writes) == writes and "0 change(s) made" in out)

print("== a webhook trigger whose secret SOPS lost")
values = sops_values()
del values[str(spec_path.parent / "automation.yaml")]["paperclip-triggers"]["fix-ci"]["secret"]
SOPS_VALUES.write_text(json.dumps(values))
out = run(url, str(spec_path))
check("dry run plans a new secret", "trigger n8n: a new secret, with its URL, to SOPS at paperclip-triggers/fix-ci" in out)
old_secret = fake.hook_secrets[hook["id"]]
out = run(url, str(spec_path), "--apply")
stored = sops_values()[str(spec_path.parent / "automation.yaml")]["paperclip-triggers"]["fix-ci"]
check("apply rotates it and writes the new one",
      fake.hook_secrets[hook["id"]] != old_secret and stored.get("secret") == fake.hook_secrets[hook["id"]]
      and any(p == f"/api/routine-triggers/{hook['id']}/rotate-secret" for _, p, _ in fake.writes))
check("  ...and says n8n's credential has to be made again", "delete it in n8n, then run" in out)
writes = len(fake.writes)
out = run(url, str(spec_path), "--apply")
check("then nothing more", len(fake.writes) == writes and "0 change(s) made" in out)
check("  ...and the open-issues url survived the new secret",
      sops_values()[str(spec_path.parent / "automation.yaml")]["paperclip-triggers"]["fix-ci"].get("open", {}).get("url") == OPEN_URL)

print("== a webhook trigger whose open-issues url SOPS lost")
values = sops_values()
del values[str(spec_path.parent / "automation.yaml")]["paperclip-triggers"]["fix-ci"]["open"]
SOPS_VALUES.write_text(json.dumps(values))
secret_before = fake.hook_secrets[hook["id"]]
out = run(url, str(spec_path))
check("dry run plans only the url", "its routine's open-issues url to SOPS at paperclip-triggers/fix-ci/open/url" in out
      and "a new secret" not in out)
writes = len(fake.writes)
out = run(url, str(spec_path), "--apply")
stored = sops_values()[str(spec_path.parent / "automation.yaml")]["paperclip-triggers"]["fix-ci"]
check("apply writes it back without a new secret", stored.get("open", {}).get("url") == OPEN_URL
      and fake.hook_secrets[hook["id"]] == secret_before and len(fake.writes) == writes)
check("no webhook secret is ever printed",
      not any(secret in text for text in OUTPUTS for secret in fake.hook_secrets.values()))

def refused(what, change, message):
    bad = json.loads(json.dumps(SPEC))
    change(bad)
    bad_path = spec_path.with_name("bad.json")
    bad_path.write_text(json.dumps(bad))
    writes = len(fake.writes)
    proc = run(url, str(bad_path), "--apply", ok=False)
    check(f"{what} is refused before signing in", proc.returncode != 0 and message in proc.stderr
          and "Approve" not in proc.stdout and len(fake.writes) == writes)


refused("a webhook trigger without a signing mode",
        lambda s: s["routines"][0]["triggers"].append({"label": "hook", "kind": "webhook"}), "only bearer is allowed")
refused("a webhook trigger signed with none",
        lambda s: s["routines"][0]["triggers"].append({"label": "hook", "kind": "webhook", "signingMode": "none",
                                                       "secretsTo": "paperclip-triggers/x"}), "only bearer is allowed")
refused("a webhook trigger without secretsTo",
        lambda s: s["routines"][0]["triggers"].append({"label": "hook", "kind": "webhook", "signingMode": "bearer"}),
        "needs secretsTo")
refused("two webhook triggers writing to one place",
        lambda s: s["routines"][0]["triggers"].append({"label": "hook", "kind": "webhook", "signingMode": "bearer",
                                                       "secretsTo": "paperclip-triggers/fix-ci"}), "two webhook triggers")
refused("webhook triggers without webhookTriggers", lambda s: s.pop("webhookTriggers"), "needs webhookTriggers")

print("== a SOPS file this key can't decrypt")
writes, secret_before = len(fake.writes), fake.hook_secrets[hook["id"]]
saved = SOPS_VALUES.read_text()
SOPS_VALUES.write_text("{}")
proc = run(url, str(spec_path), "--apply", ok=False)
SOPS_VALUES.write_text(saved)
check("stops before touching the trigger", proc.returncode != 0 and "can't decrypt" in proc.stderr
      and fake.hook_secrets[hook["id"]] == secret_before
      and not any("rotate-secret" in path for _, path, _ in fake.writes[writes:]))
refused("watchOpen on a schedule trigger",
        lambda s: s["routines"][0]["triggers"][0].update(watchOpen=True), "watchOpen is true or false, on a webhook")
refused("an unknown trigger kind",
        lambda s: s["routines"][0]["triggers"].append({"label": "hook", "kind": "email"}), "only api, schedule, webhook")
refused("a harness agent on Paperclip's own runner", lambda s: s["agents"][-1].update(runner="paperclip"),
        "needs runner legacy")
refused("a harness agent in an environment the spec doesn't have",
        lambda s: s["agents"][-1].update(environment="nowhere"), "isn't one in the spec")
refused("Codex on its ACP engine", lambda s: s["agents"][-1]["adapterConfig"].pop("engine"), "needs engine cli")
refused("the Gemini adapter on its ACP engine",
        lambda s: s["agents"].append({"name": "Antigravity", "adapterType": "gemini_local", "environment": "workbench-claude",
                                      **HARNESS, "adapterConfig": {"model": "auto"}}), "needs engine cli")
refused("max effort", lambda s: s["agents"][-2]["adapterConfig"].update(effort="max"), "xhigh is the most")
refused("a key in an environment's config",
        lambda s: s["environments"][0]["config"].update(privateKey="x"), "not in config")
refused("an environment that copies logins in", lambda s: s["environments"][0]["config"].update(useHostAuth=False),
        "useHostAuth has to be true")

print("== repos by rule")
JUSTIN_TOKEN, AGENT_TOKEN, AGENT = "gh-justin", "gh-agent", "flickering-text-387"
OWNER = "Justin-Arnold"
GUARDS = [
    {"name": "Only agent branches for collaborators", "target": "branch", "enforcement": "active",
     "conditions": {"ref_name": {"include": ["~ALL"], "exclude": ["refs/heads/agent/**/*"]}},
     "rules": [{"type": "creation"}, {"type": "update", "parameters": {"update_allows_fetch_and_merge": False}},
               {"type": "deletion"}, {"type": "non_fast_forward"}],
     "bypass_actors": [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]},
    {"name": "No tags from collaborators", "target": "tag", "enforcement": "active",
     "conditions": {"ref_name": {"include": ["~ALL"], "exclude": []}},
     "rules": [{"type": "creation"}, {"type": "update"}, {"type": "deletion"}],
     "bypass_actors": [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]},
]


def gh_repo(name, private=False, archived=False, fork=False, branch="main", owner=OWNER, about=None):
    return {"name": name, "full_name": f"{owner}/{name}", "owner": {"login": owner}, "private": private,
            "archived": archived, "fork": fork, "default_branch": branch, "description": about,
            "html_url": f"https://github.com/{owner}/{name}"}


def paged(items, query):
    """A list as GitHub pages it, but one to a page unless per_page says otherwise, so an unpaged read misses some."""
    size = int(query.get("per_page", ["1"])[0])
    page = int(query.get("page", ["1"])[0])
    return items[(page - 1) * size:page * size]


class FakeGitHub:
    """GitHub as the applier uses it: Justin's token for everything but the agents' own invitations."""

    def __init__(self):
        self.repos = [gh_repo("lab", branch="master", about="The lab."), gh_repo("phyle"),
                      gh_repo("secret-thing", private=True), gh_repo("old", archived=True),
                      gh_repo("forked", fork=True), gh_repo("skipme"), gh_repo("theirs", owner="someone")]
        self.rulesets = {"Justin-Arnold/lab": [dict(g, id=i + 1) for i, g in enumerate(GUARDS)],
                         "Justin-Arnold/phyle": [dict(GUARDS[0], id=3, enforcement="evaluate")]}
        self.collaborators = {"Justin-Arnold/lab": "write"}
        self.invitations = [{"id": 7, "repository": {"full_name": "Justin-Arnold/secret-thing"},
                             "invitee": {"login": AGENT}, "permissions": "write"}]
        self.writes = []
        self.lock = threading.Lock()

    def handle(self, method, path, query, body, auth):
        if path == "/user/repos":
            assert auth == JUSTIN_TOKEN
            return 200, paged(self.repos, query)
        if path == "/user/repository_invitations":
            assert auth == AGENT_TOKEN, "only the agents' account sees its invitations"
            return 200, paged([i for i in self.invitations if i["invitee"]["login"] == AGENT], query)
        m = re.fullmatch(r"/user/repository_invitations/(\d+)", path)
        if m and method == "PATCH":
            assert auth == AGENT_TOKEN, "only the agents' account accepts its invitations"
            invite = next(i for i in self.invitations if i["id"] == int(m[1]))
            self.invitations.remove(invite)
            self.collaborators[invite["repository"]["full_name"]] = invite["permissions"]
            self.writes.append(("accept", invite["repository"]["full_name"]))
            return 204, None
        assert auth == JUSTIN_TOKEN, f"{method} {path} as {auth}"
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/(rulesets|invitations|collaborators)(?:/([^/]+))?(/permission)?", path)
        full, kind, item, permission = m[1], m[2], m[3], m[4]
        if kind == "rulesets":
            have = self.rulesets.setdefault(full, [])
            if method == "POST":
                ruleset = dict(body, id=len(sum(self.rulesets.values(), [])) + 10)
                have.append(ruleset)
                self.writes.append(("ruleset", full))
                return 201, ruleset
            if method == "PUT":
                i = next(i for i, r in enumerate(have) if r["id"] == int(item))
                have[i] = dict(body, id=int(item))
                self.writes.append(("ruleset", full))
                return 200, have[i]
            if item:
                ruleset = next(r for r in have if r["id"] == int(item))
                # GitHub adds its own fields and leaves out parameters that are false or empty.
                rules = [{"type": r["type"], **({"parameters": {k: v for k, v in r["parameters"].items() if v}}
                                                 if any((r.get("parameters") or {}).values()) else {})}
                         for r in ruleset["rules"]]
                return 200, {**ruleset, "rules": rules, "source": full, "node_id": "x", "_links": {}}
            return 200, paged([{k: r[k] for k in ("id", "name", "target", "enforcement")} for r in have], query)
        if kind == "invitations":
            return 200, paged([i for i in self.invitations if i["repository"]["full_name"] == full], query)
        if permission:
            return 200, {"role_name": self.collaborators[full]}
        if method == "PUT":
            # The account must never get a repo before its rules.
            names = {r["name"]: r for r in self.rulesets.get(full, [])}
            assert all(names.get(g["name"], {}).get("enforcement") == "active" for g in GUARDS), f"{full} unguarded"
            assert body == {"permission": "push"}, body
            self.invitations.append({"id": 100 + len(self.writes), "repository": {"full_name": full},
                                     "invitee": {"login": item}, "permissions": "write"})
            self.writes.append(("invite", full))
            return 201, {}
        return (204, None) if full in self.collaborators else (404, {"message": "Not Found"})


github = FakeGitHub()
gh_server = serve(github)
gh_url = f"http://127.0.0.1:{gh_server.server_address[1]}"
REPO_SPEC = json.loads(json.dumps(SPEC))
REPO_SPEC["repos"] = {
    "owner": OWNER, "visibility": ["public", "private"], "skipArchived": True, "skipForks": True,
    "exclude": ["skipme", "ghost"], "baseRefs": {"phyle": "dev"},
    "project": {"description": "Worktrees from {baseRef}.", "status": "in_progress",
                "executionWorkspacePolicy": {"enabled": True, "defaultMode": "isolated_workspace",
                                             "allowIssueOverride": False,
                                             "workspaceStrategy": {"type": "git_worktree", "baseRef": "{baseRef}",
                                                                   "branchTemplate": "agent/paperclip/{{issue.identifier}}-{{slug}}"}}},
    "github": {"collaborator": AGENT, "permission": "push", "rulesetFiles": ["guard-branches.json", "guard-tags.json"],
               "token": {"sopsFile": "workbench.yaml", "path": "github/token"}},
    "paperclipSecret": {"name": "GITHUB_TOKEN", "sopsFile": "workbench.yaml", "path": "github/token"},
}
repo_spec = spec_path.with_name("repo-spec.json")
repo_spec.write_text(json.dumps(REPO_SPEC))
for name, guard in zip(REPO_SPEC["repos"]["github"]["rulesetFiles"], GUARDS):
    repo_spec.with_name(name).write_text(json.dumps(guard))
(spec_path.parent / "workbench.yaml").write_text("sops")
values = sops_values()
values[str(spec_path.parent / "workbench.yaml")] = {"github": {"token": AGENT_TOKEN}}
SOPS_VALUES.write_text(json.dumps(values))

writes = len(fake.writes)
out = run(url, str(repo_spec), github=gh_url)
check("repos: dry run writes nothing anywhere", len(fake.writes) == writes and github.writes == [])
check("repos: the rule picks owned, live, unexcluded repos, public and private",
      "repos: 3 of Justin-Arnold's (public, private)" in out
      and not any(f"Justin-Arnold/{name}" in out for name in ("old", "forked", "skipme")) and "someone" not in out)
check("repos: a name the rule gives that isn't a repo is reported", "! repos: ghost isn't one of Justin-Arnold's repos" in out)
check("repos: Paperclip's clone token is planned from SOPS", "+ secret GITHUB_TOKEN (from github/token)" in out)
check("repos: a guarded repo is left alone", "= github Justin-Arnold/lab" in out)
check("repos: drifted and missing rules, then the account",
      "~ github Justin-Arnold/phyle: ruleset Only agent branches for collaborators put back, ruleset No tags from "
      "collaborators added, flickering-text-387 invited (push), and accepts" in out)
check("repos: a waiting invitation gets accepted",
      "~ github Justin-Arnold/secret-thing: flickering-text-387 accepts its waiting invitation" in out)
check("repos: a project for each repo", "+ project phyle on https://github.com/Justin-Arnold/phyle" in out
      and "+ project secret-thing on https://github.com/Justin-Arnold/secret-thing" in out)

out = run(url, str(repo_spec), "--apply", github=gh_url)
order = [w for w in github.writes if w[1] == "Justin-Arnold/phyle"]
check("repos: apply puts the rules on before inviting the account",
      order == [("ruleset", "Justin-Arnold/phyle"), ("ruleset", "Justin-Arnold/phyle"),
                ("invite", "Justin-Arnold/phyle"), ("accept", "Justin-Arnold/phyle")])
check("repos: every picked repo ends up guarded, with the account on it",
      all(github.collaborators.get(f"Justin-Arnold/{n}") == "write" for n in ("lab", "phyle", "secret-thing"))
      and all(sorted(r["name"] for r in github.rulesets[f"Justin-Arnold/{n}"] if r["enforcement"] == "active")
              == sorted(g["name"] for g in GUARDS) for n in ("lab", "phyle", "secret-thing"))
      and not github.invitations)
check("repos: nothing touches the skipped repos", not any(w[1].endswith(("/old", "/forked", "/skipme")) for w in github.writes))
check("repos: Paperclip gets the agents' token as GITHUB_TOKEN", fake.secret_values.get("GITHUB_TOKEN") == AGENT_TOKEN)
check("repos: no GitHub token is ever printed", not any(t in text for text in OUTPUTS for t in (JUSTIN_TOKEN, AGENT_TOKEN)))
phyle = next((p for p in fake.state["projects"] if p["name"] == "phyle"), {})
lab = next((p for p in fake.state["projects"] if p["name"] == "lab"), {})
check("repos: a repo's project works from its own base branch",
      phyle.get("workspaces", [{}])[0].get("defaultRef") == "dev"
      and phyle.get("executionWorkspacePolicy", {}).get("workspaceStrategy", {}).get("baseRef") == "dev"
      and lab.get("workspaces", [{}])[0].get("defaultRef") == "master")
check("repos: a project carries the repo's description", lab.get("description") == "The lab.\n\nWorktrees from master.")
writes, gh_writes = len(fake.writes), len(github.writes)
out = run(url, str(repo_spec), "--apply", github=gh_url)
check("repos: a second run changes nothing", len(fake.writes) == writes and len(github.writes) == gh_writes
      and "0 change(s) made" in out)


def refused_repos(what, change, message):
    bad = json.loads(json.dumps(REPO_SPEC))
    bad["repos"]["github"]["rulesets"] = json.loads(json.dumps(GUARDS))
    change(bad)
    names = []
    for i, ruleset in enumerate(bad["repos"]["github"].pop("rulesets")):
        names.append(f"bad-ruleset-{i}.json")
        spec_path.with_name(names[-1]).write_text(json.dumps(ruleset))
    bad["repos"]["github"]["rulesetFiles"] = names
    bad_path = spec_path.with_name("bad-repos.json")
    bad_path.write_text(json.dumps(bad))
    writes, gh_writes = len(fake.writes), len(github.writes)
    proc = run(url, str(bad_path), "--apply", ok=False, github=gh_url)
    check(f"repos: {what} is refused before signing in", proc.returncode != 0 and message in proc.stderr
          and "Approve" not in proc.stdout and len(fake.writes) == writes and len(github.writes) == gh_writes)


refused_repos("more than push", lambda s: s["repos"]["github"].update(permission="admin"), "has to be push")
refused_repos("a branch rule that lets main through",
              lambda s: s["repos"]["github"]["rulesets"][0]["conditions"]["ref_name"]["exclude"].append("refs/heads/main"),
              "must keep the account to agent/** branches")
refused_repos("a rule that allows force pushes",
              lambda s: s["repos"]["github"]["rulesets"][0]["rules"].pop(), "must keep the account to agent/** branches")
refused_repos("rules only evaluated", lambda s: s["repos"]["github"]["rulesets"][1].update(enforcement="evaluate"),
              "must keep the account to agent/** branches")
refused_repos("a bypass for anyone but admins",
              lambda s: s["repos"]["github"]["rulesets"][0]["bypass_actors"].append(
                  {"actor_id": 1, "actor_type": "Integration", "bypass_mode": "always"}),
              "must keep the account to agent/** branches")
refused_repos("no clone token", lambda s: s["repos"].pop("paperclipSecret"), "repos doesn't say paperclipSecret")
gh_server.shutdown()

server.shutdown()
if failures:
    sys.exit(f"{len(failures)} check(s) failed")
print("all checks passed")
