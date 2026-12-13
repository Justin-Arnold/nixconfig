# nix build .#checks.<system>.paperclip-spec
#
# The Hermes agents in Paperclip's spec are the ones on the agents host, at their ports, and
# every routine has an agent from the spec and its description file. Its SSH environments are
# the workbench users Paperclip runs, at workbench's address, pinning its host key. `agents`
# and `workbench` are the real hosts' configs, not the eval-test examples.
{ pkgs, lib, agents, workbench }:
let
  spec = lib.importJSON ../../scripts/agents/paperclip-spec.json;
  facts = import ../workbench/facts.nix;
  # What each of workbench's Paperclip users needs from its environment.
  lanes = lib.mapAttrs' (name: _: lib.nameValuePair "agent-${name}" {
    host = facts.address;
    username = "agent-${name}";
    remoteWorkspacePath = "/home/agent-${name}/paperclip";
    knownHosts = "${facts.address} ${facts.sshHostKey}";
  }) (lib.filterAttrs (_: agent: agent.paperclip) workbench.workbench.agents);
  environments = lib.listToAttrs (map (env: lib.nameValuePair env.config.username {
    inherit (env.config) host username remoteWorkspacePath knownHosts;
  }) (spec.environments or [ ]));
  # The Codex agent's CODEX_HOME, which workbench links to its login
  # (hosts/workbench/agents.nix says why).
  codexHomes = map (agent: agent.adapterConfig.env.CODEX_HOME or null)
    (lib.filter (agent: agent.adapterType == "codex_local") spec.agents);
  wantCodexHomes = lib.optional (workbench.workbench.agents ? codex && workbench.workbench.agents.codex.paperclip)
    "/paperclip/agent-codex/.codex";
  onHost = lib.mapAttrs (_: agent: "http://127.0.0.1:${toString agent.port}")
    agents.roles.hermesAgents.instances;
  inSpec = lib.listToAttrs (map (agent: lib.nameValuePair (lib.toLower agent.name) agent.adapterConfig.apiBaseUrl)
    (lib.filter (agent: agent.adapterType == "hermes_gateway") spec.agents));
  names = map (agent: agent.name) spec.agents;
  badRoutines = lib.filter (routine: !(lib.elem routine.assignee names)
    || !(builtins.pathExists (../../scripts/agents + "/${routine.descriptionFile}"))) (spec.routines or [ ]);
  watch = agents.agents.watch;
  triage = lib.findFirst (routine: routine.title == watch.intake.routineTitle) null (spec.routines or [ ]);
  health = agents.agents.labHealth;
  findings = lib.findFirst (routine: routine.title == health.routineTitle) null (spec.routines or [ ]);
  scan = agents.agents.notes.scan;
  vaultFindings = lib.findFirst (routine: routine.title == scan.routineTitle) null (spec.routines or [ ]);
in
assert lib.assertMsg (onHost == inSpec)
  "scripts/agents/paperclip-spec.json doesn't match hosts/agents/agents.nix: ${builtins.toJSON { inherit onHost inSpec; }}";
assert lib.assertMsg (lanes == environments)
  "scripts/agents/paperclip-spec.json's environments don't match workbench's Paperclip users (hosts/workbench/agents.nix, facts.nix): ${builtins.toJSON { inherit lanes environments; }}";
assert lib.assertMsg (!(spec ? repos) || spec.repos.github.collaborator == (workbench.workbench.github.login or null))
  "scripts/agents/paperclip-spec.json: repos.github.collaborator is ${spec.repos.github.collaborator or "unset"}, but workbench's agents push as ${workbench.workbench.github.login or "nobody"} (hosts/workbench/agents.nix)";
assert lib.assertMsg (codexHomes == wantCodexHomes)
  "scripts/agents/paperclip-spec.json: the Codex agent's adapterConfig.env.CODEX_HOME is ${builtins.toJSON codexHomes}, workbench links ${builtins.toJSON wantCodexHomes} to its login";
assert lib.assertMsg (badRoutines == [ ])
  "scripts/agents/paperclip-spec.json: these routines name an agent or a description file that doesn't exist: ${builtins.toJSON (map (r: r.title) badRoutines)}";
# n8n starts the triage through this routine's webhook and waits while one of its issues is open;
# agent-watch finds it by its title.
assert lib.assertMsg (!(watch.enable && watch.intake.enable) || (triage != null && triage.assignee == "Monitor"
  && lib.any (trigger: trigger.kind == "webhook" && (trigger.watchOpen or false)) (triage.triggers or [ ])))
  "scripts/agents/paperclip-spec.json has no routine for the monitor titled ${builtins.toJSON watch.intake.routineTitle} with a webhook trigger that has watchOpen (agents.watch.intake.routineTitle)";
# lab-health runs this routine by its title with the monitor's key, which runs only the monitor's own.
assert lib.assertMsg (!health.active || (findings != null && findings.assignee == "Monitor"))
  "scripts/agents/paperclip-spec.json has no routine for the monitor titled ${builtins.toJSON health.routineTitle} (agents.labHealth.routineTitle)";
# notes-scan runs this routine the same way.
assert lib.assertMsg (!scan.active || (vaultFindings != null && vaultFindings.assignee == "Monitor"))
  "scripts/agents/paperclip-spec.json has no routine for the monitor titled ${builtins.toJSON scan.routineTitle} (agents.notes.scan.routineTitle)";
pkgs.writeText "paperclip-spec" (builtins.toJSON inSpec)
