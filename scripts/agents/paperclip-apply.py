#!/usr/bin/env python3
"""Bring Paperclip's company, settings, agents and routines in line with paperclip-spec.json.

Uses only Paperclip's documented REST API (/api/openapi.json), and only for
what the spec names:

- the company, found by its issue prefix: whether a new agent waits for the
  board's approval
- the instance's experimental settings the spec names, like environments
- SSH environments, matched by name: their settings, never their key. A
  missing one is made with the private key read from the SOPS file and path
  the spec names, which Paperclip keeps as a secret of its own; the key is
  never printed, and an existing environment's key is left alone.
- repos, picked by the spec's rule (an owner, public or private, archived
  and forks skipped, a list to leave out), read from GitHub as Justin (gh's
  sign-in, or GH_TOKEN). For each: GitHub's rulesets that keep the agents'
  account to agent/** branches, put back if they drift, then that account as
  a collaborator, its invitation accepted with its own token from SOPS. The
  rulesets go on before the account, so it never has a repo without them.
  Paperclip gets that token once, as the company secret it clones private
  repos with, and a project for each repo from the rule's template.
- projects, matched by name: description, status and workspace policy. A
  missing one is made with its repo workspace; a workspace that differs is
  only reported.
- labels: creates the missing ones. Paperclip can't change a label, so a
  colour that differs is only reported.
- agents, matched by name: role, reporting line, the adapter settings the
  spec lists, timed heartbeats, and whether they may create agents. Keys the
  spec leaves out are left alone. A Hermes agent that's missing is hired with
  its API key taken from the company secret named in apiKeySecret, and
  approved. A harness agent (Claude Code, Codex, Grok Build, Antigravity) is
  hired the same way with the runner, SSH environment and instructions the
  spec names, and those are kept in line too. Other agents, like the concierge,
  join through an invite, so they're never created, and their adapter
  settings are only reported.
- routines, matched by title: description (from the markdown file the spec
  names), assignee, priority, concurrency and catch-up policies, declared
  variables, and triggers matched by label. A routine that's missing is
  created active. A routine paused or archived in Paperclip stays that way.
- webhook triggers, for n8n: signed with bearer only. Paperclip shows a
  trigger's secret once, when it's made, so this writes its URL (on the
  spec's webhookTriggers.baseUrl, the server block on agents that only n8n
  can reach) and secret straight into the SOPS file the spec names, at the
  trigger's secretsTo, without printing either. A trigger whose URL or
  secret isn't there gets a new secret the same way; n8n's credential for it
  then has to be made again (n8n-apply.py says how). A trigger marked
  watchOpen also gets its routine's open-issues query written beside them,
  at <secretsTo>/open/url, for n8n to wait on before it fires again.
- never deletes anything, and reads or writes no secret except a webhook
  trigger's, a new environment's key and the repos' GitHub token, as above. An agent's API key is
  only checked to come from a company secret.

It's a dry run unless you pass --apply. It acts as the board. With
PAPERCLIP_BOARD_KEY set it uses that key; otherwise it starts a CLI sign-in,
prints a link to approve in the browser where you're signed in to Paperclip,
and revokes the key that sign-in gave it before it exits.

usage:
  scripts/agents/paperclip-apply.py [--url https://paperclip.servicestack.xyz] [--apply]
"""
import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_SPEC = pathlib.Path(__file__).with_name("paperclip-spec.json")
REDACTED = "***REDACTED***"

# Operations this script relies on; it refuses to run if the instance doesn't
# document all of them.
REQUIRED = [
    ("post", "/api/cli-auth/challenges"),
    ("get", "/api/cli-auth/challenges/{id}"),
    ("post", "/api/cli-auth/revoke-current"),
    ("get", "/api/companies"),
    ("get", "/api/companies/{companyId}"),
    ("patch", "/api/companies/{companyId}"),
    ("get", "/api/companies/{companyId}/labels"),
    ("post", "/api/companies/{companyId}/labels"),
    ("get", "/api/companies/{companyId}/secrets"),
    ("post", "/api/companies/{companyId}/secrets"),
    ("get", "/api/companies/{companyId}/agents"),
    ("post", "/api/companies/{companyId}/agent-hires"),
    ("patch", "/api/agents/{id}"),
    ("patch", "/api/agents/{id}/permissions"),
    ("post", "/api/agents/{id}/approve"),
    ("get", "/api/companies/{companyId}/routines"),
    ("post", "/api/companies/{companyId}/routines"),
    ("patch", "/api/routines/{id}"),
    ("get", "/api/routines/{id}"),
    ("post", "/api/routines/{id}/triggers"),
    ("patch", "/api/routine-triggers/{id}"),
    ("post", "/api/routine-triggers/{id}/rotate-secret"),
    ("get", "/api/instance/settings/experimental"),
    ("patch", "/api/instance/settings/experimental"),
    ("get", "/api/companies/{companyId}/environments"),
    ("post", "/api/companies/{companyId}/environments"),
    ("patch", "/api/environments/{id}"),
    ("get", "/api/companies/{companyId}/projects"),
    ("post", "/api/companies/{companyId}/projects"),
    ("patch", "/api/projects/{id}"),
    ("post", "/api/projects/{id}/workspaces"),
    ("get", "/api/agents/{id}/instructions-bundle/file"),
    ("put", "/api/agents/{id}/instructions-bundle/file"),
]

# A routine's settings and what Paperclip assumes when the spec doesn't say.
ROUTINE_DEFAULTS = {"priority": "medium", "concurrencyPolicy": "coalesce_if_active", "catchUpPolicy": "skip_missed"}
# A declared variable, filled in the way Paperclip stores it.
VARIABLE_DEFAULTS = {"label": None, "type": "text", "defaultValue": None, "required": True, "options": []}
TRIGGER_KINDS = {"schedule", "api", "webhook"}
TRIGGER_KEYS = ("enabled", "cronExpression", "timezone")
# Where a webhook trigger's URL and secret go in SOPS.
SECRETS_TO = re.compile(r"paperclip-triggers/[a-z0-9-]+")

# What Paperclip assumes when an agent's runtimeConfig.heartbeat doesn't say.
HEARTBEAT_DEFAULTS = {"enabled": False, "intervalSec": 0, "wakeOnDemand": True, "maxConcurrentRuns": 20}

# Adapters that run a vendor's CLI. Here they run it on workbench over SSH,
# where the CLI's login is, so they hold no secret in Paperclip.
HARNESS_ADAPTERS = {"claude_local", "codex_local", "grok_local", "gemini_local"}
# Adapters whose settings this script changes. The OpenClaw adapter keeps its
# gateway token and device key in the same settings, so it's only checked.
PATCHABLE_ADAPTERS = {"hermes_gateway"} | HARNESS_ADAPTERS
# Their ACP engine can't use the login on the remote machine, so these run
# the CLI instead.
CLI_ENGINE_ADAPTERS = {"claude_local", "codex_local", "gemini_local"}
# A harness agent's instructions are one file, made from the files the spec
# lists.
INSTRUCTIONS_ENTRY = "AGENTS.md"
# An SSH environment's settings that aren't its key.
ENVIRONMENT_KEYS = ("host", "port", "username", "remoteWorkspacePath", "knownHosts", "strictHostKeyChecking",
                    "useHostAuth")


class Paperclip:
    def __init__(self, base):
        self.base = base.rstrip("/")
        self.key = None

    def call(self, method, path, body=None, missing_ok=False):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method.upper())
        if self.key:
            req.add_header("Authorization", f"Bearer {self.key}")
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as err:
            if missing_ok and err.code == 404:
                return None
            detail = err.read().decode(errors="replace")[:300]
            sys.exit(f"{method.upper()} {path.split('?')[0]} failed: HTTP {err.code} {detail}")
        except urllib.error.URLError as err:
            sys.exit(f"cannot reach {self.base}: {err.reason}")
        return json.loads(raw) if raw else None


def sign_in(pc, command="paperclip-apply", client="scripts/agents/paperclip-apply.py"):
    """A board key from Paperclip's CLI sign-in, once Justin approves it."""
    challenge = pc.call("post", "/api/cli-auth/challenges", {
        "command": command,
        "clientName": client,
        "requestedAccess": "board",
    })
    url = challenge.get("approvalUrl") or pc.base + challenge["approvalPath"]
    print(f"Approve this sign-in in the browser where you're signed in to Paperclip:\n  {url}")
    poll = f"/api{challenge['pollPath']}?token={urllib.parse.quote(challenge['token'])}"
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        status = pc.call("get", poll).get("status")
        if status == "approved":
            return challenge["boardApiToken"]
        if status in ("cancelled", "expired"):
            sys.exit(f"sign-in {status}")
        time.sleep(2)
    sys.exit("sign-in wasn't approved within 10 minutes")


def show(value):
    return json.dumps(value) if not isinstance(value, str) else value


def secret_ref(binding):
    return binding.get("secretId") if isinstance(binding, dict) and binding.get("type") == "secret_ref" else None


def check_routines(spec, spec_dir):
    """Refuse a spec whose routines can't be applied, before signing in."""
    agents = {agent["name"] for agent in spec["agents"]}
    titles = set()
    secrets_to = set()
    for routine in spec.get("routines", []):
        title = routine["title"]
        if title in titles:
            sys.exit(f"routine {title} is in the spec twice")
        titles.add(title)
        if routine["assignee"] not in agents:
            sys.exit(f"routine {title}: its assignee {routine['assignee']} isn't an agent in the spec")
        if not (spec_dir / routine["descriptionFile"]).is_file():
            sys.exit(f"routine {title}: {routine['descriptionFile']} doesn't exist")
        labels = [t["label"] for t in routine.get("triggers", [])]
        if len(labels) != len(set(labels)):
            sys.exit(f"routine {title}: two triggers share a label")
        for trigger in routine.get("triggers", []):
            label = trigger["label"]
            if trigger["kind"] not in TRIGGER_KINDS:
                sys.exit(f"routine {title}: trigger {label} is a {trigger['kind']} trigger; only "
                         f"{', '.join(sorted(TRIGGER_KINDS))} are allowed")
            if "watchOpen" in trigger and (trigger["kind"] != "webhook" or not isinstance(trigger["watchOpen"], bool)):
                sys.exit(f"routine {title}: trigger {label}'s watchOpen is true or false, on a webhook trigger")
            if trigger["kind"] != "webhook":
                continue
            if trigger.get("signingMode") != "bearer":
                sys.exit(f"routine {title}: webhook trigger {label} is signed with {trigger.get('signingMode') or 'nothing'}; "
                         "only bearer is allowed, so firing it takes the secret n8n holds")
            if not SECRETS_TO.fullmatch(trigger.get("secretsTo", "")):
                sys.exit(f"routine {title}: webhook trigger {label} needs secretsTo, like paperclip-triggers/<name>")
            if trigger["secretsTo"] in secrets_to:
                sys.exit(f"routine {title}: two webhook triggers write to {trigger['secretsTo']}")
            secrets_to.add(trigger["secretsTo"])
    hooks = spec.get("webhookTriggers") or {}
    if secrets_to and not (hooks.get("sopsFile") and hooks.get("baseUrl", "").startswith("https://")):
        sys.exit("the spec has webhook triggers, so it needs webhookTriggers.sopsFile and an https webhookTriggers.baseUrl")


def check_harness(spec, spec_dir):
    """Refuse a spec whose environments, projects or harness agents can't be applied, before signing in."""
    environments = [env["name"] for env in spec.get("environments", [])]
    if len(environments) != len(set(environments)):
        sys.exit("two environments in the spec share a name")
    for env in spec.get("environments", []):
        config = env.get("config", {})
        missing = [k for k in ENVIRONMENT_KEYS if k not in config]
        if missing:
            sys.exit(f"environment {env['name']} doesn't say {', '.join(missing)}")
        if not config["useHostAuth"]:
            sys.exit(f"environment {env['name']}: useHostAuth has to be true, so the CLIs use their own logins there")
        if "privateKey" in config or "privateKeySecretRef" in config:
            sys.exit(f"environment {env['name']}: its key goes in privateKey.sopsFile and .path, not in config")
        key = env.get("privateKey", {})
        if not (key.get("sopsFile") and key.get("path")):
            sys.exit(f"environment {env['name']} needs privateKey.sopsFile and privateKey.path")
        if not (spec_dir / key["sopsFile"]).is_file():
            sys.exit(f"environment {env['name']}: {key['sopsFile']} doesn't exist")
    projects = [project["name"] for project in spec.get("projects", [])]
    if len(projects) != len(set(projects)):
        sys.exit("two projects in the spec share a name")
    for agent in spec["agents"]:
        name = agent["name"]
        efforts = {k: agent.get("adapterConfig", {}).get(k) for k in ("effort", "modelReasoningEffort", "reasoningEffort")}
        if "max" in efforts.values():
            sys.exit(f"agent {name} asks for max effort; xhigh is the most any agent gets")
        if agent["adapterType"] not in HARNESS_ADAPTERS:
            continue
        if agent["adapterType"] in CLI_ENGINE_ADAPTERS and agent["adapterConfig"].get("engine") != "cli":
            sys.exit(f"agent {name} needs engine cli: the ACP engine can't use the login on workbench")
        if agent.get("runner") != "legacy":
            sys.exit(f"agent {name} needs runner legacy: Paperclip's own runner brings binaries that don't run on NixOS")
        if agent.get("environment") not in environments:
            sys.exit(f"agent {name}: its environment {agent.get('environment')} isn't one in the spec")
        if not agent.get("instructions"):
            sys.exit(f"agent {name} has no instructions")
        for part in agent["instructions"]:
            if not (spec_dir / part["file"]).is_file():
                sys.exit(f"agent {name}: {part['file']} doesn't exist")


def instructions(agent, spec_dir):
    """A harness agent's AGENTS.md: the files the spec lists, each under its heading if it has one."""
    parts = []
    for part in agent["instructions"]:
        text = (spec_dir / part["file"]).read_text().strip()
        parts.append(f"## {part['heading']}\n\n{text}" if part.get("heading") else text)
    return "\n\n".join(parts) + "\n"


def same_setting(key, want, have):
    """Whether an adapter setting matches. Paperclip keeps env values as
    {type: plain, value} and never shows them, so a value it hides counts as
    the same; only the names can be checked."""
    if key != "env" or not isinstance(want, dict) or not isinstance(have, dict):
        return want == have
    for name, value in want.items():
        stored = have.get(name)
        if isinstance(stored, dict) and stored.get("type") == "plain":
            if stored.get("value") not in (REDACTED, value):
                return False
        elif stored != value:
            return False
    return True


def differs(want, have):
    """The keys of want that have doesn't match, looking inside objects so keys only Paperclip sets don't count."""
    have = have or {}
    out = {}
    for key, value in want.items():
        if isinstance(value, dict) and isinstance(have.get(key), dict):
            if differs(value, have[key]):
                out[key] = value
        elif have.get(key) != value:
            out[key] = value
    return out


def sops_path(path):
    """paperclip-triggers/fix-ci as sops wants it: ["paperclip-triggers"]["fix-ci"]."""
    return "".join(f'["{part}"]' for part in path.split("/"))


def sops_env():
    return {**os.environ, "SOPS_AGE_KEY_FILE": os.environ.get(
        "SOPS_AGE_KEY_FILE", str(pathlib.Path.home() / ".config/sops/age/keys.txt"))}


def sops_read(file, path):
    """One value from a SOPS file, or exit saying why not. The value is never printed."""
    done = subprocess.run(["sops", "decrypt", "--extract", sops_path(path), str(file)],
                          env=sops_env(), capture_output=True, text=True)
    if done.returncode != 0 or not done.stdout.strip():
        sys.exit(f"sops can't read {path} from {file}: {done.stderr.strip()[:300] or 'it is empty'}")
    return done.stdout


class TriggerSecrets:
    """Webhook triggers' URLs and secrets, in one SOPS file. Neither is ever printed."""

    def __init__(self, spec, spec_dir, board):
        self.board = board.rstrip("/")
        hooks = spec.get("webhookTriggers") or {}
        self.file = (spec_dir / hooks["sopsFile"]).resolve() if hooks.get("sopsFile") else None
        self.base = hooks.get("baseUrl", "").rstrip("/")
        self.env = sops_env()
        self.checked = False

    def readable(self):
        """Stop unless sops can decrypt the file, so a missing key never looks like a missing secret."""
        if self.checked:
            return
        done = subprocess.run(["sops", "decrypt", str(self.file)], env=self.env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        if done.returncode != 0:
            sys.exit(f"sops can't decrypt {self.file} with {self.env['SOPS_AGE_KEY_FILE']}, so webhook triggers "
                     f"can't be checked or made: {done.stderr.strip()[:300]}")
        self.checked = True

    def url(self, public_id):
        return f"{self.base}/api/routine-triggers/public/{public_id}/fire"

    def open_url(self, cid, routine_id):
        """The routine's issues that are still to do or in progress: what n8n waits on before it fires again."""
        return (f"{self.board}/api/companies/{cid}/issues?originKind=routine_execution&originId={routine_id}"
                "&status=todo,in_progress")

    def _get(self, path):
        done = subprocess.run(["sops", "decrypt", "--extract", sops_path(path), str(self.file)],
                              env=self.env, capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else None

    def holds(self, path, public_id):
        """Whether SOPS has this trigger's URL at path, with a secret beside it."""
        self.readable()
        return self._get(f"{path}/url") == self.url(public_id) and bool(self._get(f"{path}/secret"))

    def holds_open(self, path, open_url):
        self.readable()
        return self._get(f"{path}/open/url") == open_url

    def write(self, path, material, public_id, open_url=None):
        value = {"url": self.url(public_id), "secret": material["webhookSecret"]}
        if open_url:
            value["open"] = {"url": open_url}
        done = subprocess.run(["sops", "set", "--value-stdin", str(self.file), sops_path(path)],
                              input=json.dumps(value), env=self.env, capture_output=True, text=True)
        if done.returncode != 0:
            sys.exit(f"sops couldn't set {path} in {self.file.name}: {done.stderr.strip()[:300]}\n"
                     "Run this again: the trigger gets a new secret, written the same way.")

    def write_open(self, path, open_url):
        done = subprocess.run(["sops", "set", "--value-stdin", str(self.file), sops_path(f"{path}/open")],
                              input=json.dumps({"url": open_url}), env=self.env, capture_output=True, text=True)
        if done.returncode != 0:
            sys.exit(f"sops couldn't set {path}/open in {self.file.name}: {done.stderr.strip()[:300]}")


def variables(declared):
    """Declared variables by name, with Paperclip's defaults filled in."""
    return {v["name"]: {k: v.get(k, default) for k, default in VARIABLE_DEFAULTS.items()} for v in declared or []}


def trigger_body(trigger):
    body = {"kind": trigger["kind"], "label": trigger["label"], "enabled": trigger.get("enabled", True)}
    if trigger["kind"] == "schedule":
        body.update(cronExpression=trigger["cronExpression"], timezone=trigger["timezone"])
    if trigger["kind"] == "webhook":
        body["signingMode"] = trigger["signingMode"]
    return body


def describe_trigger(trigger):
    if trigger["kind"] == "webhook":
        what = "its URL, secret and routine's open-issues url" if trigger.get("watchOpen") else "its URL and secret"
        return f"{trigger['label']}: webhook, {what} to SOPS at {trigger['secretsTo']}"
    return f"{trigger['label']}: {trigger.get('cronExpression', trigger['kind'])}"


def add_trigger(pc, cid, routine_id, trigger, secrets):
    if trigger["kind"] == "webhook":
        # Paperclip shows the secret only now, so make sure it can be kept first.
        secrets.readable()
    made = pc.call("post", f"/api/routines/{routine_id}/triggers", trigger_body(trigger))
    if trigger["kind"] == "webhook":
        open_url = secrets.open_url(cid, routine_id) if trigger.get("watchOpen") else None
        secrets.write(trigger["secretsTo"], made["secretMaterial"], made["trigger"]["publicId"], open_url)
        print(f"    wrote its URL and secret to SOPS at {trigger['secretsTo']}; scripts/automation/n8n-apply.py "
              "--apply makes n8n's credential for it (delete an older one in n8n first)")


def apply_routines(pc, cid, spec, spec_dir, agents, write):
    if "routines" not in spec:
        return 0
    secrets = TriggerSecrets(spec, spec_dir, pc.base)
    changes = 0
    have = {}
    for routine in pc.call("get", f"/api/companies/{cid}/routines"):
        have.setdefault(routine["title"], routine)
    agent_name = {a["id"]: name for name, a in agents.items()}

    for routine in spec["routines"]:
        title = routine["title"]
        description = (spec_dir / routine["descriptionFile"]).read_text().strip()
        assignee = routine["assignee"]
        assignee_id = agents.get(assignee, {}).get("id")
        settings = {k: routine.get(k, v) for k, v in ROUTINE_DEFAULTS.items()}
        triggers = routine.get("triggers", [])
        cur = have.get(title)

        if cur is None:
            changes += 1
            when = ", ".join(describe_trigger(t) for t in triggers) or "no triggers"
            print(f"  + routine {title} (for {assignee}, {when})")
            if write:
                if assignee_id is None:
                    sys.exit(f"routine {title}: its assignee {assignee} doesn't exist in Paperclip")
                created = pc.call("post", f"/api/companies/{cid}/routines", {
                    "title": title, "description": description, "assigneeAgentId": assignee_id,
                    "status": "active", "variables": routine.get("variables", []), **settings})
                for trigger in triggers:
                    add_trigger(pc, cid, created["id"], trigger, secrets)
            continue
        if cur.get("status") == "archived":
            print(f"  ! routine {title} is archived in Paperclip (left alone)")
            continue

        notes = []
        patch = {}
        if (cur.get("description") or "").strip() != description:
            patch["description"] = description
            notes.append("description")
        if cur.get("assigneeAgentId") != assignee_id:
            if assignee_id is None and write:
                sys.exit(f"routine {title}: its assignee {assignee} doesn't exist in Paperclip")
            patch["assigneeAgentId"] = assignee_id
            notes.append(f"assignee {agent_name.get(cur.get('assigneeAgentId'), 'nobody')} -> {assignee}")
        for key, value in settings.items():
            if cur.get(key) != value:
                patch[key] = value
                notes.append(f"{key} {show(cur.get(key))} -> {show(value)}")
        stored = variables(cur.get("variables"))
        want = variables(routine.get("variables"))
        if any(stored.get(name) != v for name, v in want.items()):
            patch["variables"] = routine.get("variables", [])
            notes.append("variables " + ", ".join(sorted(n for n, v in want.items() if stored.get(n) != v)))

        listed = cur.get("triggers") or []
        if any(t.get("kind") == "webhook" for t in [*triggers, *listed]):
            # Only the routine itself shows a webhook's publicId and signing mode.
            listed = pc.call("get", f"/api/routines/{cur['id']}").get("triggers") or []
        by_label = {t.get("label"): t for t in listed}
        new_triggers = []
        trigger_patches = []
        rotations = []
        open_urls = []
        for trigger in triggers:
            old = by_label.get(trigger["label"])
            if old is None:
                new_triggers.append(trigger)
                notes.append(f"new trigger {describe_trigger(trigger)}")
                continue
            if old.get("kind") != trigger["kind"]:
                print(f"  ! routine {title}: trigger {trigger['label']} is a {old.get('kind')} trigger, "
                      f"the spec says {trigger['kind']} (not changed)")
                continue
            body = trigger_body(trigger)
            drift = {k: body[k] for k in TRIGGER_KEYS if k in body and old.get(k) != body[k]}
            if drift:
                trigger_patches.append((old["id"], drift))
                notes += [f"trigger {trigger['label']} {k} {show(old.get(k))} -> {show(v)}" for k, v in drift.items()]
            if trigger["kind"] != "webhook":
                continue
            if old.get("signingMode") != trigger["signingMode"]:
                print(f"  ! routine {title}: webhook trigger {trigger['label']} is signed with "
                      f"{old.get('signingMode')}, the spec says {trigger['signingMode']} (not changed: delete it "
                      "in Paperclip and run this again)")
            elif not secrets.holds(trigger["secretsTo"], old["publicId"]):
                open_url = secrets.open_url(cid, cur["id"]) if trigger.get("watchOpen") else None
                rotations.append((old["id"], trigger["secretsTo"], open_url))
                notes.append(f"trigger {trigger['label']}: a new secret, with its URL, to SOPS at {trigger['secretsTo']} "
                             "(SOPS doesn't have this trigger's)")
            elif trigger.get("watchOpen") and not secrets.holds_open(trigger["secretsTo"], secrets.open_url(cid, cur["id"])):
                open_urls.append((trigger["secretsTo"], secrets.open_url(cid, cur["id"])))
                notes.append(f"trigger {trigger['label']}: its routine's open-issues url to SOPS at "
                             f"{trigger['secretsTo']}/open/url")
        for label, old in by_label.items():
            if label not in {t["label"] for t in triggers}:
                print(f"  ? routine {title}: {old.get('kind')} trigger {label} exists only in Paperclip (left alone)")
        if cur.get("status") != "active":
            print(f"  ! routine {title} is {cur.get('status')} in Paperclip (left alone)")

        if notes:
            changes += 1
            print(f"  ~ routine {title}: " + ", ".join(notes))
            if write:
                if patch:
                    pc.call("patch", f"/api/routines/{cur['id']}", patch)
                for trigger in new_triggers:
                    add_trigger(pc, cid, cur["id"], trigger, secrets)
                for trigger_id, drift in trigger_patches:
                    pc.call("patch", f"/api/routine-triggers/{trigger_id}", drift)
                for path, open_url in open_urls:
                    secrets.write_open(path, open_url)
                for trigger_id, path, open_url in rotations:
                    rotated = pc.call("post", f"/api/routine-triggers/{trigger_id}/rotate-secret", {})
                    secrets.write(path, rotated["secretMaterial"], rotated["trigger"]["publicId"], open_url)
                    print(f"    n8n's credential for {path} now holds the old secret: delete it in n8n, then run "
                          "scripts/automation/n8n-apply.py --apply")
        else:
            print(f"  = routine {title}")

    for title, routine in sorted(have.items()):
        if title not in {r["title"] for r in spec["routines"]} and routine.get("status") != "archived":
            print(f"  ? routine {title} exists only in Paperclip (left alone)")
    return changes


class GitHub:
    """GitHub's REST API with one account's token. GITHUB_API_URL points it elsewhere, for the tests."""

    def __init__(self, token):
        self.base = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
        self.token = token

    def call(self, method, path, body=None, missing_ok=False):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method.upper())
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as err:
            if missing_ok and err.code == 404:
                return None
            detail = err.read().decode(errors="replace")[:300]
            sys.exit(f"GitHub {method.upper()} {path.split('?')[0]} failed: HTTP {err.code} {detail}")
        except urllib.error.URLError as err:
            sys.exit(f"cannot reach {self.base}: {err.reason}")
        return json.loads(raw) if raw else {}

    def pages(self, path):
        out, page = [], 1
        while True:
            batch = self.call("get", f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
            out += batch
            if len(batch) < 100:
                return out
            page += 1


def justin_github():
    """GitHub as Justin: GH_TOKEN if it's set, or gh's own sign-in. The token is never printed."""
    token = os.environ.get("GH_TOKEN")
    if not token:
        done = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
        if done.returncode != 0 or not done.stdout.strip():
            sys.exit(f"the spec's repos need GitHub: sign in with `gh auth login` ({done.stderr.strip()[:200]})")
        token = done.stdout.strip()
    return GitHub(token)


def check_repos(spec, spec_dir):
    """Refuse a repo rule that would give the agents' account more than agent/** branches."""
    rule = spec.get("repos")
    if not rule:
        return
    for key in ("owner", "visibility", "project", "github", "paperclipSecret"):
        if key not in rule:
            sys.exit(f"repos doesn't say {key}")
    if not set(rule["visibility"]) <= {"public", "private"}:
        sys.exit("repos.visibility takes public and private")
    access = rule["github"]
    # The rulesets are files of their own, which the smoke test also holds agent-scratch to.
    try:
        access["rulesets"] = [json.loads((spec_dir / name).read_text()) for name in access.get("rulesetFiles", [])]
    except (OSError, ValueError) as err:
        sys.exit(f"repos.github.rulesetFiles: {err}")
    if access.get("permission") != "push":
        sys.exit("repos.github.permission has to be push: more would let the account change the repo's settings and rules")
    for item, where in ((access.get("token") or {}, "repos.github.token"), (rule["paperclipSecret"], "repos.paperclipSecret")):
        if not (item.get("sopsFile") and item.get("path")):
            sys.exit(f"{where} needs sopsFile and path")
        if not (spec_dir / item["sopsFile"]).is_file():
            sys.exit(f"{where}: {item['sopsFile']} doesn't exist")
    rulesets = {r.get("target"): r for r in access.get("rulesets", []) if r.get("enforcement") == "active"}
    branch, tag = rulesets.get("branch"), rulesets.get("tag")
    every = {"creation", "update", "deletion"}
    guarded = branch and tag and every | {"non_fast_forward"} <= {r["type"] for r in branch["rules"]} \
        and every <= {r["type"] for r in tag["rules"]} \
        and all(r["conditions"]["ref_name"]["include"] == ["~ALL"] for r in (branch, tag)) \
        and all(x.startswith("refs/heads/agent/") for x in branch["conditions"]["ref_name"]["exclude"]) \
        and tag["conditions"]["ref_name"]["exclude"] == [] \
        and all(a.get("actor_type") == "RepositoryRole" and a.get("actor_id") == 5
                for r in (branch, tag) for a in r.get("bypass_actors", []))
    if not guarded:
        sys.exit("repos.github.rulesets must keep the account to agent/** branches: an active branch ruleset on "
                 "~ALL that excludes only refs/heads/agent/... and stops creation, update, deletion and force "
                 "pushes, an active tag ruleset that stops all three on every tag, and no bypass but admins")


def repos_of(spec, gh):
    """The repos the rule picks, sorted by name, each with the branch its agents work from."""
    rule = spec.get("repos")
    if not rule:
        return []
    owner = rule["owner"]
    owned = [r for r in gh.pages("/user/repos?affiliation=owner&visibility=all")
             if r["owner"]["login"] == owner]
    names = {r["name"] for r in owned}
    for name in sorted((set(rule.get("exclude", [])) | set(rule.get("baseRefs", {}))) - names):
        print(f"  ! repos: {name} isn't one of {owner}'s repos")
    picked = []
    for repo in sorted(owned, key=lambda r: r["name"]):
        if (rule.get("skipArchived", True) and repo["archived"]) or (rule.get("skipForks", True) and repo["fork"]) \
                or repo["name"] in rule.get("exclude", []) \
                or ("private" if repo["private"] else "public") not in rule["visibility"]:
            continue
        picked.append({**repo, "baseRef": rule.get("baseRefs", {}).get(repo["name"]) or repo["default_branch"]})
    return picked


def repo_project(rule, repo):
    """A repo's Paperclip project, from the rule's template."""
    template = rule["project"]
    fill = lambda text: text.replace("{repo}", repo["name"]).replace("{baseRef}", repo["baseRef"])
    about = (repo.get("description") or "").strip()
    description = fill(template["description"])
    return {"name": repo["name"],
            "description": f"{about}\n\n{description}" if about else description,
            "status": template["status"],
            "workspace": {"name": repo["name"], "sourceType": "git_repo", "repoUrl": repo["html_url"],
                          "defaultRef": repo["baseRef"]},
            "executionWorkspacePolicy": json.loads(fill(json.dumps(template["executionWorkspacePolicy"])))}


def ruleset_differs(want, have):
    """Whether a ruleset on GitHub isn't the spec's: GitHub adds ids and links, and leaves out parameters that are
    false or empty, its defaults."""
    given = lambda r: {k: v for k, v in (r.get("parameters") or {}).items() if v not in (False, None, [], {})} or None
    rules = lambda rs: sorted(json.dumps({"type": r["type"], "parameters": given(r)}, sort_keys=True) for r in rs or [])
    return bool(differs({k: v for k, v in want.items() if k != "rules"}, have)) or rules(want["rules"]) != rules(have.get("rules"))


# What GitHub calls each collaborator permission when it reports it.
ROLE_NAMES = {"pull": "read", "triage": "triage", "push": "write", "maintain": "maintain", "admin": "admin"}


def apply_github(gh, agent_gh, rule, repos, write):
    """Each repo's rulesets, then the agents' account on it, then its invitations accepted as that account."""
    access = rule["github"]
    login, permission = access["collaborator"], access["permission"]
    changes = 0
    invited = set()
    for repo in repos:
        full = repo["full_name"]
        notes = []
        # Rules first, so the account never holds push access to a repo without them.
        have = {r["name"]: r for r in gh.pages(f"/repos/{full}/rulesets")}
        for ruleset in access["rulesets"]:
            current = have.get(ruleset["name"])
            if current is None:
                notes.append(f"ruleset {ruleset['name']} added")
                if write:
                    gh.call("post", f"/repos/{full}/rulesets", ruleset)
            elif ruleset_differs(ruleset, gh.call("get", f"/repos/{full}/rulesets/{current['id']}")):
                notes.append(f"ruleset {ruleset['name']} put back")
                if write:
                    gh.call("put", f"/repos/{full}/rulesets/{current['id']}", ruleset)
        if gh.call("get", f"/repos/{full}/collaborators/{login}", missing_ok=True) is None:
            if not any(i["invitee"]["login"] == login for i in gh.pages(f"/repos/{full}/invitations")):
                notes.append(f"{login} invited ({permission}), and accepts")
                invited.add(full)
                if write:
                    gh.call("put", f"/repos/{full}/collaborators/{login}", {"permission": permission})
        else:
            role = gh.call("get", f"/repos/{full}/collaborators/{login}/permission").get("role_name")
            if role != ROLE_NAMES[permission]:
                notes.append(f"{login} {role} -> {ROLE_NAMES[permission]}")
                if write:
                    gh.call("put", f"/repos/{full}/collaborators/{login}", {"permission": permission})
        if notes:
            changes += 1
            print(f"  ~ github {full}: " + ", ".join(notes))
        else:
            print(f"  = github {full}")
    # The invitations made above, and any still waiting, accepted as the agents' account.
    ours = {repo["full_name"] for repo in repos}
    # GitHub lists 30 to a page unless asked, so every list here is paged.
    for invite in agent_gh.pages("/user/repository_invitations"):
        full = invite["repository"]["full_name"]
        if full not in ours:
            continue
        if write:
            agent_gh.call("patch", f"/user/repository_invitations/{invite['id']}")
        if full in invited:
            continue  # counted with its repo above
        changes += 1
        print(f"  ~ github {full}: {login} {'accepted' if write else 'accepts'} its waiting invitation")
    return changes


def apply_company_secret(pc, cid, item, have, spec_dir, write):
    """A company secret made from SOPS when it's missing. Paperclip never shows a value, so one that exists is left alone."""
    name = item["name"]
    if name in have:
        print(f"  = secret {name}")
        return 0
    value = sops_read((spec_dir / item["sopsFile"]).resolve(), item["path"]).strip()
    print(f"  + secret {name} (from {item['path']})")
    if write:
        pc.call("post", f"/api/companies/{cid}/secrets",
                {"name": name, "value": value, "description": item.get("description")})
    return 1


def apply_instance(pc, spec, write):
    """The instance's experimental settings the spec names. Paperclip applies these to every company."""
    want = (spec.get("instance") or {}).get("experimental") or {}
    if not want:
        return 0
    have = pc.call("get", "/api/instance/settings/experimental")
    patch = differs(want, have)
    if not patch:
        print("  = instance settings")
        return 0
    print("  ~ instance settings: " + ", ".join(f"{k} {show(have.get(k))} -> {show(v)}" for k, v in patch.items()))
    if write:
        pc.call("patch", "/api/instance/settings/experimental", patch)
    return 1


def apply_environments(pc, cid, spec, spec_dir, write):
    """SSH environments, matched by name. Returns the changes and each environment's id."""
    changes = 0
    have = {env["name"]: env for env in pc.call("get", f"/api/companies/{cid}/environments")}
    ids = {name: env["id"] for name, env in have.items()}
    for env in spec.get("environments", []):
        name = env["name"]
        current = have.get(name)
        key = env["privateKey"]
        if current is None:
            # Read it even on a dry run, so a key sops can't read shows up now.
            private_key = sops_read((spec_dir / key["sopsFile"]).resolve(), key["path"])
            changes += 1
            print(f"  + environment {name} (ssh {env['config']['username']}@{env['config']['host']}, "
                  f"key from {key['path']})")
            if write:
                body = {"name": name, "driver": "ssh", "config": {**env["config"], "privateKey": private_key}}
                if "description" in env:
                    body["description"] = env["description"]
                ids[name] = pc.call("post", f"/api/companies/{cid}/environments", body)["id"]
            continue
        if current.get("driver") != "ssh":
            print(f"  ! environment {name} uses {current.get('driver')}, the spec says ssh (not changed)")
            continue
        patch = {}
        config = differs(env["config"], current.get("config"))
        if config:
            # Paperclip merges these into the stored settings, so the key stays.
            patch["config"] = config
        if "description" in env and current.get("description") != env["description"]:
            patch["description"] = env["description"]
        if not patch:
            print(f"  = environment {name}")
            continue
        changes += 1
        notes = [f"{k} {show((current.get('config') or {}).get(k))} -> {show(v)}" for k, v in config.items()]
        if "description" in patch:
            notes.append("description")
        print(f"  ~ environment {name}: " + ", ".join(notes))
        if write:
            pc.call("patch", f"/api/environments/{current['id']}", patch)
    for name in sorted(set(have) - {env["name"] for env in spec.get("environments", [])}):
        print(f"  ? environment {name} exists only in Paperclip (left alone)")
    return changes, ids


def apply_projects(pc, cid, projects, write):
    """Projects, matched by name: their settings, and a workspace on the spec's repo."""
    changes = 0
    have = {project["name"]: project for project in pc.call("get", f"/api/companies/{cid}/projects")}
    for project in projects:
        name = project["name"]
        current = have.get(name)
        workspace = project.get("workspace")
        if current is None:
            changes += 1
            print(f"  + project {name}" + (f" on {workspace['repoUrl']}" if workspace else ""))
            if write:
                body = {k: v for k, v in project.items() if k != "workspace"}
                if workspace:
                    body["workspace"] = {**workspace, "isPrimary": True}
                pc.call("post", f"/api/companies/{cid}/projects", body)
            continue
        patch = {}
        notes = []
        for key in ("description", "status"):
            if key in project and current.get(key) != project[key]:
                patch[key] = project[key]
                notes.append(f"{key} {show(current.get(key))} -> {show(project[key])}")
        policy = project.get("executionWorkspacePolicy")
        if policy is not None and differs(policy, current.get("executionWorkspacePolicy")):
            # The spec's policy replaces Paperclip's whole.
            patch["executionWorkspacePolicy"] = policy
            notes.append("workspace policy")
        repos = [w for w in current.get("workspaces") or [] if workspace and w.get("repoUrl") == workspace.get("repoUrl")]
        add_workspace = bool(workspace) and not repos
        if add_workspace:
            notes.append(f"workspace on {workspace['repoUrl']}")
        elif repos and differs({k: v for k, v in workspace.items() if k != "name"}, repos[0]):
            print(f"  ! project {name}: its workspace on {workspace['repoUrl']} differs from the spec (change it in Paperclip)")
        if not notes:
            print(f"  = project {name}")
            continue
        changes += 1
        print(f"  ~ project {name}: " + ", ".join(notes))
        if write and patch:
            pc.call("patch", f"/api/projects/{current['id']}", patch)
        if write and add_workspace:
            pc.call("post", f"/api/projects/{current['id']}/workspaces", {**workspace, "isPrimary": not current.get("workspaces")})
    for name in sorted(set(have) - {project["name"] for project in projects}):
        print(f"  ? project {name} exists only in Paperclip (left alone)")
    return changes


def apply_instructions(pc, agent_id, name, text, write):
    """A harness agent's AGENTS.md, written as a new revision when it differs."""
    detail = pc.call("get", f"/api/agents/{agent_id}/instructions-bundle/file?path={INSTRUCTIONS_ENTRY}",
                     missing_ok=True) or {}
    if detail.get("content") == text:
        return False
    print(f"  ~ agent {name}: instructions ({INSTRUCTIONS_ENTRY}) differ from the spec's")
    if write:
        pc.call("put", f"/api/agents/{agent_id}/instructions-bundle/file", {
            "path": INSTRUCTIONS_ENTRY,
            "content": text,
            "baseRevisionId": (detail.get("revision") or {}).get("id"),
        })
    return True


def apply(pc, spec, write, spec_dir=DEFAULT_SPEC.parent, github=None):
    changes = 0

    # Company: only the settings the spec lists.
    want = spec["company"]
    company = next((c for c in pc.call("get", "/api/companies") if c.get("issuePrefix") == want["issuePrefix"]), None)
    if company is None:
        sys.exit(f"no company with issue prefix {want['issuePrefix']}")
    cid = company["id"]
    company = pc.call("get", f"/api/companies/{cid}")
    patch = {k: v for k, v in want.items() if k != "issuePrefix" and company.get(k) != v}
    if patch:
        changes += 1
        print(f"  ~ company {company['name']}: " + ", ".join(f"{k} {show(company.get(k))} -> {show(v)}" for k, v in patch.items()))
        if write:
            pc.call("patch", f"/api/companies/{cid}", patch)
    else:
        print(f"  = company {company['name']}")

    # Labels: create missing, report a colour that differs, never delete.
    labels = {label["name"]: label for label in pc.call("get", f"/api/companies/{cid}/labels")}
    for label in spec["labels"]:
        have = labels.get(label["name"])
        if have is None:
            changes += 1
            print(f"  + label {label['name']} {label['color']}")
            if write:
                pc.call("post", f"/api/companies/{cid}/labels", {"name": label["name"], "color": label["color"]})
        elif have["color"].lower() != label["color"].lower():
            print(f"  ! label {label['name']} is {have['color']}, the spec says {label['color']} (Paperclip can't change it)")
        else:
            print(f"  = label {label['name']}")
    for name in sorted(set(labels) - {label["name"] for label in spec["labels"]}):
        print(f"  ? label {name} exists only in Paperclip (left alone)")

    # Environments need the instance's experimental settings first.
    changes += apply_instance(pc, spec, write)
    made, environment_ids = apply_environments(pc, cid, spec, spec_dir, write)
    changes += made

    # Repos: Paperclip's clone token, then GitHub access, so a project's first
    # clone of a private repo works, then a project for each.
    projects = list(spec.get("projects", []))
    rule = spec.get("repos")
    if rule:
        gh = github or justin_github()
        token = rule["github"]["token"]
        agent_gh = GitHub(sops_read((spec_dir / token["sopsFile"]).resolve(), token["path"]).strip())
        repos = repos_of(spec, gh)
        print(f"  repos: {len(repos)} of {rule['owner']}'s ({', '.join(rule['visibility'])})")
        have = {s["name"] for s in pc.call("get", f"/api/companies/{cid}/secrets")}
        changes += apply_company_secret(pc, cid, rule["paperclipSecret"], have, spec_dir, write)
        changes += apply_github(gh, agent_gh, rule, repos, write)
        projects += [repo_project(rule, repo) for repo in repos]
        names = [project["name"] for project in projects]
        if len(names) != len(set(names)):
            sys.exit("a project in the spec has the same name as one of the repos")
    changes += apply_projects(pc, cid, projects, write)

    # Agents, in spec order so a manager exists before the agents reporting to it.
    secrets = pc.call("get", f"/api/companies/{cid}/secrets")
    secret_by_name = {s["name"]: s for s in secrets}
    secret_name = {s["id"]: s["name"] for s in secrets}
    agents = {a["name"]: a for a in pc.call("get", f"/api/companies/{cid}/agents") if a.get("status") != "terminated"}

    for agent in spec["agents"]:
        name = agent["name"]
        manager = agent.get("reportsTo")
        manager_id = None
        if manager is not None:
            manager_id = agents.get(manager, {}).get("id")
            if manager_id is None and write:
                sys.exit(f"agent {name} reports to {manager}, which doesn't exist")
        heartbeat = agent.get("heartbeat", {})
        role = agent.get("role", "general")
        have = agents.get(name)

        if have is None and agent["adapterType"] in HARNESS_ADAPTERS:
            environment_id = environment_ids.get(agent["environment"])
            changes += 1
            print(f"  + agent {name} ({role}, {agent['adapterType']} {agent['adapterConfig'].get('model')}, "
                  f"in environment {agent['environment']}, reports to {manager or 'nobody'})")
            if write:
                if environment_id is None:
                    sys.exit(f"agent {name}'s environment {agent['environment']} doesn't exist")
                body = {
                    "name": name,
                    "role": role,
                    "reportsTo": manager_id,
                    "adapterType": agent["adapterType"],
                    "runner": agent["runner"],
                    "adapterConfig": agent["adapterConfig"],
                    "defaultEnvironmentId": environment_id,
                    "instructionsBundle": {"entryFile": INSTRUCTIONS_ENTRY,
                                           "files": {INSTRUCTIONS_ENTRY: instructions(agent, spec_dir)}},
                    "runtimeConfig": {"heartbeat": heartbeat},
                    "permissions": {"canCreateAgents": agent.get("canCreateAgents", False)},
                }
                for key in ("title", "capabilities"):
                    if key in agent:
                        body[key] = agent[key]
                created = pc.call("post", f"/api/companies/{cid}/agent-hires", body)["agent"]
                if created.get("status") == "pending_approval":
                    created = pc.call("post", f"/api/agents/{created['id']}/approve")
                agents[name] = created
            continue

        if have is None:
            if agent["adapterType"] not in PATCHABLE_ADAPTERS:
                print(f"  ! agent {name} is missing; a {agent['adapterType']} agent joins through an invite")
                continue
            secret = secret_by_name.get(agent.get("apiKeySecret"))
            if secret is None:
                print(f"  ! agent {name} is missing and can't be hired: its apiKeySecret isn't a company secret")
                continue
            changes += 1
            print(f"  + agent {name} ({role}, {agent['adapterConfig'].get('apiBaseUrl')}, "
                  f"key from secret {secret['name']}, reports to {manager or 'nobody'})")
            if write:
                body = {
                    "name": name,
                    "role": role,
                    "reportsTo": manager_id,
                    "adapterType": agent["adapterType"],
                    "adapterConfig": {
                        **agent["adapterConfig"],
                        "apiKey": {"type": "secret_ref", "secretId": secret["id"], "version": "latest"},
                    },
                    "runtimeConfig": {"heartbeat": heartbeat},
                    "permissions": {"canCreateAgents": agent.get("canCreateAgents", False)},
                }
                for key in ("title", "capabilities"):
                    if key in agent:
                        body[key] = agent[key]
                created = pc.call("post", f"/api/companies/{cid}/agent-hires", body)["agent"]
                if created.get("status") == "pending_approval":
                    created = pc.call("post", f"/api/agents/{created['id']}/approve")
                agents[name] = created
            continue

        notes = []
        patch = {}
        for key in ("role", "title", "capabilities"):
            if key in agent and have.get(key) != agent[key]:
                patch[key] = agent[key]
                notes.append(f"{key} {show(have.get(key))} -> {show(agent[key])}")
        if "reportsTo" in agent and have.get("reportsTo") != manager_id:
            if manager_id is not None or manager is None:
                patch["reportsTo"] = manager_id
            notes.append(f"reports to {manager or 'nobody'}")
        if "environment" in agent:
            environment_id = environment_ids.get(agent["environment"])
            if have.get("defaultEnvironmentId") != environment_id or environment_id is None:
                if environment_id is not None:
                    patch["defaultEnvironmentId"] = environment_id
                elif write:
                    sys.exit(f"agent {name}'s environment {agent['environment']} doesn't exist")
                notes.append(f"environment -> {agent['environment']}")

        if have.get("adapterType") != agent["adapterType"]:
            print(f"  ! agent {name} uses {have.get('adapterType')}, the spec says {agent['adapterType']} (not changed)")
        else:
            config = have.get("adapterConfig") or {}
            drift = {k: v for k, v in agent["adapterConfig"].items() if not same_setting(k, v, config.get(k))}
            if drift and agent["adapterType"] in PATCHABLE_ADAPTERS:
                # Paperclip merges these keys into the stored settings, so the
                # API key and anything else not named here stay as they are.
                patch["adapterConfig"] = drift
                notes += [f"{k} {show(config.get(k))} -> {show(v)}" for k, v in drift.items()]
            elif drift:
                for k, v in drift.items():
                    print(f"  ! agent {name}: {k} is {show(config.get(k))}, the spec says {show(v)} (change it in Paperclip)")
            if agent["adapterType"] in PATCHABLE_ADAPTERS - HARNESS_ADAPTERS:
                secret_id = secret_ref(config.get("apiKey"))
                if secret_id is None:
                    print(f"  ! agent {name}: its API key isn't a company secret reference")
                elif "apiKeySecret" in agent and secret_name.get(secret_id) != agent["apiKeySecret"]:
                    print(f"  ! agent {name}: its API key comes from secret {secret_name.get(secret_id)}, "
                          f"the spec says {agent['apiKeySecret']} (not changed)")

        runtime = have.get("runtimeConfig") or {}
        current = {**HEARTBEAT_DEFAULTS, **(runtime.get("heartbeat") or {})}
        beat = {k: v for k, v in heartbeat.items() if current.get(k) != v}
        if beat:
            # Paperclip replaces runtimeConfig whole, so send it back with only
            # the heartbeat keys changed.
            patch["runtimeConfig"] = {**runtime, "heartbeat": {**(runtime.get("heartbeat") or {}), **beat}}
            notes += [f"heartbeat.{k} {show(current.get(k))} -> {show(v)}" for k, v in beat.items()]
            if REDACTED in json.dumps(patch["runtimeConfig"]):
                sys.exit(f"agent {name}'s runtimeConfig came back redacted; refusing to write it")

        can_create = bool((have.get("permissions") or {}).get("canCreateAgents"))
        permissions = "canCreateAgents" in agent and can_create != agent["canCreateAgents"]
        if permissions:
            notes.append(f"canCreateAgents {show(can_create)} -> {show(agent['canCreateAgents'])}")

        if notes:
            changes += 1
            print(f"  ~ agent {name}: " + ", ".join(notes))
            if write and patch:
                agents[name] = pc.call("patch", f"/api/agents/{have['id']}", patch)
            if write and permissions:
                # Any active member may assign tasks whatever this says.
                pc.call("patch", f"/api/agents/{have['id']}/permissions",
                        {"canCreateAgents": agent["canCreateAgents"], "canAssignTasks": True})

        instructions_differ = False
        if agent["adapterType"] in HARNESS_ADAPTERS and have.get("adapterType") == agent["adapterType"]:
            instructions_differ = apply_instructions(pc, have["id"], name, instructions(agent, spec_dir), write)
            changes += instructions_differ

        if not notes and not instructions_differ:
            key_from = secret_name.get(secret_ref((have.get("adapterConfig") or {}).get("apiKey")))
            where = f" (key from secret {key_from})" if key_from else ""
            if "environment" in agent:
                where = f" (in environment {agent['environment']})"
            print(f"  = agent {name}{where}")

    for name in sorted(set(agents) - {agent["name"] for agent in spec["agents"]}):
        print(f"  ? agent {name} exists only in Paperclip (left alone)")

    return changes + apply_routines(pc, cid, spec, spec_dir, agents, write)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="https://paperclip.servicestack.xyz")
    ap.add_argument("--spec", default=str(DEFAULT_SPEC))
    ap.add_argument("--apply", action="store_true", help="make the changes (default: only show them)")
    args = ap.parse_args()

    spec_path = pathlib.Path(args.spec)
    spec = json.loads(spec_path.read_text())
    check_routines(spec, spec_path.parent)
    check_harness(spec, spec_path.parent)
    check_repos(spec, spec_path.parent)
    pc = Paperclip(args.url)

    documented = pc.call("get", "/api/openapi.json").get("paths", {})
    missing = [f"{m.upper()} {p}" for m, p in REQUIRED if m not in documented.get(p, {})]
    if missing:
        sys.exit("this Paperclip doesn't document: " + ", ".join(missing))

    pc.key = os.environ.get("PAPERCLIP_BOARD_KEY")
    signed_in = not pc.key
    if signed_in:
        pc.key = sign_in(pc)
    try:
        mode = "applying" if args.apply else "dry run (pass --apply to make these changes)"
        print(f"{args.url}: {mode}")
        changes = apply(pc, spec, args.apply, spec_path.parent)
        print(f"{changes} change(s) {'made' if args.apply else 'pending'}")
    finally:
        if signed_in:
            try:
                pc.call("post", "/api/cli-auth/revoke-current")
            except SystemExit as err:
                print(f"couldn't revoke this run's board key: {err}", file=sys.stderr)


if __name__ == "__main__":
    main()
