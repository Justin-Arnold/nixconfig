# The Hermes agents on this host (roles.hermesAgents) and their models.
#
# Paperclip owns the work: it assigns issues, wakes an agent through its API
# server, and records what happened. Each agent reads and updates its issues
# through Paperclip's MCP server with its own key. None of them can change a
# running system; anything that would goes to the board as an approval.
#
# A new agent needs hermes/<name>/api-server-key in secrets/hosts/agents.yaml
# before the next switch, and hermes/<name>/ssh-key too if it works on
# workbench.
#
# Adding an agent's Paperclip key: create the key in Paperclip, put it in
# secrets/hosts/agents.yaml as hermes/<name>/paperclip-key, then add the name
# to withPaperclipKey. Until then the agent runs without Paperclip tools.
{ config, lib, pkgs, ... }:
let
  withPaperclipKey = [ "coordinator" "engineer" "researcher" "reviewer" "infra" "monitor" "evaluator" "scout" "assistant" ];

  paperclipKey = name:
    lib.optionalAttrs (lib.elem name withPaperclipKey) { PAPERCLIP_AGENT_KEY = "hermes/${name}/paperclip-key"; };

  # Codex through each agent's own ChatGPT login (a device code per agent, so
  # one agent's token refresh can't sign the others out). The account decides
  # which models it gets, and `sudo hermes-agent <name> model` lists them; quit
  # the picker without choosing. Each agent falls back a generation, so one
  # retired model doesn't stop its runs.
  codex = name: { provider = "openai-codex"; inherit name; };

  # Claude through the Anthropic API, on a key from the Console's Default
  # workspace (anthropic/api-key), capped only by the organization's spend
  # limit and credits. Only agents that name it get the key.
  claude = name: { provider = "anthropic"; inherit name; };

  # Grok through xAI's own sign-in on Justin's X Premium plan, a device code
  # per agent like Codex (`sudo hermes-agent <name> auth add xai-oauth`).
  # Its weekly pool is small and Grok Bot shares it, so it's only ever a
  # fallback, from another family than Codex: it costs nothing until Codex
  # fails. An agent that isn't signed in yet skips it.
  grok = name: { provider = "xai-oauth"; inherit name; };

  # Which model does which job. When another family leads, change it here,
  # and keep the reviewer on a different family from the engineer and infra
  # (an assertion below holds that).
  lanes = {
    # GPT-6.3 Astra, in Codex since 2026-12-11. OpenAI puts it ahead of Opus
    # 5.5 on Terminal-Bench 4.1 at about a third of the cost per task, and
    # it gets about 3x the plan's usage of 6.2.
    best = codex "gpt-6.3-astra";
    # What the agents ran on before Astra, known to work with them.
    previous = codex "gpt-6.1-sol";
    middle = codex "gpt-6.1-terra";
    middlePrevious = codex "gpt-5.6-terra";
    grok = grok "grok-4.6";
    opus = claude "claude-opus-5-5";
    sonnet = claude "claude-sonnet-5-5";
  };

  # Effort is what eats a plan, so xhigh is the most any agent gets, and
  # none gets max, ultra or Codex's persistent mode.
  allowedEfforts = [ "minimal" "low" "medium" "high" "xhigh" ];

  # A model's family, by its provider, for keeping review in another family.
  familyOf = m: {
    openai-codex = "OpenAI";
    anthropic = "Anthropic";
    xai-oauth = "xAI";
    gemini = "Google";
  }.${m.provider} or m.provider;

  # Justin's vault (./notes.nix), for every agent once it's on.
  notes = config.agents.notes.enable && config.agents.notes.toAgents;

  # Every agent's soul ends with the same section on asking Justin, so a
  # question reaches his phone and his answer wakes the agent; with the
  # vault on, a section on the vault comes before it.
  soulWith = name: extra: builtins.readFile ./souls/${name}.md + extra
    + lib.optionalString notes (builtins.readFile ./souls/vault.md)
    + builtins.readFile ./souls/asking-justin.md;
  soulOf = name: soulWith name "";

  # Who takes which issue, from scripts/agents/routing.json (./routing.nix).
  routing = import ./routing.nix {
    inherit lib familyOf allowedEfforts;
    spec = lib.importJSON ../../scripts/agents/paperclip-spec.json;
    table = lib.importJSON ../../scripts/agents/routing.json;
    hermes = agents;
  };

  # workbench, where the engineer's, reviewer's, infra's and the evaluator's
  # terminal and file tools act. Its address and host key are in its facts; with the key, each
  # of them logs in as agent-<name> with hermes/<name>/ssh-key and gets the
  # terminal and file toolsets.
  workbenchFacts = import ../workbench/facts.nix;
  workbench = workbenchFacts.address;
  workbenchHostKey = workbenchFacts.sshHostKey;
  onWorkbench = workbenchHostKey != null;

  # The toolsets and terminal of an agent that works on workbench.
  onWorkbenchAs = name: {
    toolsets = [ "memory" "todo" "session_search" ] ++ lib.optionals onWorkbench [ "terminal" "file" ];
    terminal.ssh = if onWorkbench then {
      host = workbench;
      user = "agent-${name}";
      keySecret = "hermes/${name}/ssh-key";
      knownHosts = "${workbench} ${workbenchHostKey}";
      cwd = "/home/agent-${name}/work";
    } else null;
  };

  agents = config.roles.hermesAgents.instances;

  # Read-only lab tools (Proxmox, Beszel, Kuma, Alerta) for the coordinator,
  # infra, the researcher and the monitor, and read-only GitHub for the coordinator and
  # the researcher (02. Areas/Homelab/Hosts/agents.md in Justin's vault,
  # "Lab state"). A source is on once it's in observeReady, with its credential in
  # secrets/hosts/agents.yaml; Proxmox needs its nodes and CA here too.
  observeReady = [ "proxmox" "beszel" "kuma" "alerta" ];
  withGithubToken = true;
  # Two nodes, tried in turn (proxmox1 and proxmox8; proxmox2 is the GPU
  # node), and the cluster's CA certificate, /etc/pve/pve-root-ca.pem on any
  # node. Each node's certificate names its address.
  proxmoxNodes = [ "10.0.0.22" "10.0.0.101" ];
  proxmoxCa = ./proxmox-ca.pem;
  dashboard = "10.0.0.151";
  lab118 = "10.118.0.1";

  observe = config.roles.hermesAgents.observe;
  observing = lib.any (source: source != null) (lib.attrValues observe);
  observers = map (name: "hermes-${name}") (lib.attrNames (lib.filterAttrs (_: a: a.observe.enable) agents));
  hostOf = url: lib.head (lib.splitString ":" (lib.last (lib.splitString "://" url)));

  # Runs the hermes CLI as one agent, against that agent's state, e.g.
  # `sudo hermes-agent coordinator auth add openai-codex`.
  hermesAgentCli = pkgs.writeShellApplication {
    name = "hermes-agent";
    runtimeInputs = [ pkgs.util-linux ];
    text = ''
      known="${lib.concatStringsSep " " (lib.attrNames agents)}"
      if [ $# -lt 1 ] || [[ " $known " != *" $1 "* ]]; then
        echo "usage: hermes-agent <$known> <hermes arguments>" >&2
        exit 2
      fi
      name="$1"
      shift
      home="/var/lib/hermes-$name"
      # A prompt (-z, -q) runs in the agent's own gateway, in the folder this
      # command started from. The service can't see /home, so it refuses
      # anything started there (invalid_params); start from the agent's
      # workspace. --in still picks another folder.
      case "$name" in
      ${lib.concatStrings (lib.mapAttrsToList (n: inst: ''
        ${n}) cd ${lib.escapeShellArg inst.workingDirectory} ;;
      '') agents)}
      esac
      exec runuser -u "hermes-$name" -- env HOME="$home" HERMES_HOME="$home/.hermes" HERMES_MANAGED=true \
        ${lib.getExe' config.roles.hermesAgents.package "hermes"} "$@"
    '';
  };
in
{
  roles.hermesAgents = {
    enable = true;

    # Session titles and the post-turn memory review, for every agent, on
    # Codex's middle tier. Left unset they'd run on each agent's main model,
    # which for the reviewer is Claude on the metered key.
    sideTasks = {
      title_generation = lanes.middle;
      background_review = lanes.middle;
    };

    anthropic.keySecret = "anthropic/api-key";

    # Paperclip shows what they write as Markdown, so they write for it.
    apiServerHint = builtins.readFile ./souls/paperclip-writing.md;

    # Jev, TypeSafe's decision model, as a tool for every agent; each SOUL.md
    # says when to use it. What they send it is text from Paperclip or public
    # sources only (02. Areas/Homelab/Hosts/agents.md in Justin's vault).
    jev.enable = true;

    # Web search through SearXNG on this VM (./searxng.nix), for the agents
    # with web.enable. The server reads only pages a search or a page it read
    # gave it (02. Areas/Homelab/Hosts/agents.md in Justin's vault,
    # "Web search").
    web.searxngUrl = lib.mkIf config.agents.searxng.enable config.agents.searxng.url;

    # Justin's vault through the vault service's socket, for every agent
    # (./notes.nix). It knows which agent is calling from the socket, so
    # none of them holds a key for it.
    notes = {
      enable = notes;
      socket = lib.mkIf config.agents.notes.enable config.agents.notes.socket;
    };

    observe = {
      proxmox = if lib.elem "proxmox" observeReady && proxmoxNodes != [ ] && proxmoxCa != null then {
        urls = map (address: "https://${address}:8006") proxmoxNodes;
        caFile = proxmoxCa;
      } else null;
      beszel = if lib.elem "beszel" observeReady then {
        url = "https://beszel.servicestack.xyz";
        user = "hello+beszelagents@justin-arnold.com";
      } else null;
      # The status page made for the agents: every monitor, no links or tags.
      kuma = if lib.elem "kuma" observeReady then { url = "http://${lab118}:3002"; slug = "agents"; } else null;
      alerta = if lib.elem "alerta" observeReady then { url = "http://${lab118}:5000"; } else null;
    };

    instances = {
      # Paperclip's CEO: breaks objectives into issues and assigns them.
      coordinator = {
        uid = 3201;
        port = 8642;
        model = lanes.best;
        fallbacks = [ lanes.previous lanes.grok lanes.opus ];
        settings.agent.reasoning_effort = "medium";
        soul = soulWith "coordinator" routing.section;
        secrets = paperclipKey "coordinator";
        observe.enable = observing;
        github.enable = withGithubToken;
      };

      # Writes code, on workbench once its host key is above.
      engineer = onWorkbenchAs "engineer" // {
        uid = 3202;
        port = 8643;
        model = lanes.best;
        fallbacks = [ lanes.previous lanes.grok lanes.opus ];
        settings.agent.reasoning_effort = "high";
        soul = soulOf "engineer";
        secrets = paperclipKey "engineer";
      };

      # Reviews the engineer's and infra's pull requests when Paperclip hands
      # them over, on Claude, so code is read by a different model family
      # from the one that wrote it. It reads and tests on workbench, and
      # never pushes or changes a pull request; its verdict goes to
      # Paperclip and its findings to the PR as a comment.
      reviewer = onWorkbenchAs "reviewer" // {
        uid = 3204;
        port = 8645;
        model = lanes.opus;
        fallbacks = [ lanes.sonnet lanes.grok lanes.best ];
        soul = soulOf "reviewer";
        secrets = paperclipKey "reviewer";
        extraDenyCommands = [ "git push*" "gh pr create*" "gh pr edit*" "gh pr close*" "gh pr ready*" ];
        settings.agent.reasoning_effort = "high";
      };

      # Prepares pull requests to nixconfig and checks them with Nix on
      # workbench. Switching a host stays with Justin.
      infra = onWorkbenchAs "infra" // {
        uid = 3205;
        port = 8646;
        model = lanes.best;
        fallbacks = [ lanes.previous lanes.grok lanes.opus ];
        settings.agent.reasoning_effort = "high";
        soul = soulOf "infra";
        secrets = paperclipKey "infra";
        observe.enable = observing;
      };

      # Answers questions and writes them up, on Codex like the coordinator.
      # Its fallbacks stay off Claude: it has no Anthropic key. It and the
      # scout are the agents that search the web.
      researcher = {
        uid = 3203;
        port = 8644;
        model = lanes.best;
        fallbacks = [ lanes.previous lanes.grok ];
        settings.agent.reasoning_effort = "medium";
        soul = soulOf "researcher";
        secrets = paperclipKey "researcher";
        observe.enable = observing;
        github.enable = withGithubToken;
        web.enable = config.agents.searxng.enable;
      };

      # Watches the lab: triages the alerts n8n hands it and
      # writes the daily health review (Paperclip routines). It only reads,
      # and has no terminal. Codex's middle tier, since it runs up to 30
      # times a day on the same plan as the others, at low effort.
      monitor = {
        uid = 3206;
        port = 8647;
        model = lanes.middle;
        fallbacks = [ lanes.middlePrevious lanes.grok ];
        settings.agent.reasoning_effort = "low";
        soul = soulOf "monitor";
        secrets = paperclipKey "monitor";
        observe.enable = observing;
      };

      # Checks the routing table against evidence: a weekly scoreboard from
      # what Paperclip recorded, and a monthly eval that gives every lane the
      # same tasks (scripts/agents/lane-eval). It scores on workbench, where
      # it can read and run the lanes' pull requests but not push or change
      # them, and proposes routing changes as issues. The raw Paperclip API
      # is for runs and costs, which no other Paperclip tool reads.
      evaluator = onWorkbenchAs "evaluator" // {
        uid = 3207;
        port = 8648;
        model = lanes.best;
        fallbacks = [ lanes.previous lanes.grok ];
        settings.agent.reasoning_effort = "medium";
        soul = soulWith "evaluator" routing.section;
        secrets = paperclipKey "evaluator";
        github.enable = withGithubToken;
        paperclipApi.enable = true;
        extraDenyCommands = [ "git push*" "gh pr create*" "gh pr edit*" "gh pr merge*" "gh pr ready*" ];
      };

      # Looks once a day for new models in the lanes' CLIs and new releases
      # of what the lab runs, and asks Justin about what it finds. Codex's
      # middle tier at low effort, like the monitor: most days it finds
      # nothing.
      scout = {
        uid = 3208;
        port = 8649;
        model = lanes.middle;
        fallbacks = [ lanes.middlePrevious lanes.grok ];
        settings.agent.reasoning_effort = "low";
        soul = soulOf "scout";
        secrets = paperclipKey "scout";
        github.enable = withGithubToken;
        web.enable = config.agents.searxng.enable;
      };

      # Justin's assistant: a brief each morning, the week's plan on Sundays,
      # and the reminders the Concierge files for it, to Telegram through
      # board-bridge's cards and to a note in the vault. It reads the vault,
      # Paperclip and GitHub; it has no web search, since it reads his
      # private notes and has no need to look anything up. Paperclip's raw
      # API is only to read: no other tool lists the cards waiting on him.
      assistant = {
        uid = 3209;
        port = 8651;
        model = lanes.best;
        fallbacks = [ lanes.previous lanes.grok ];
        settings.agent.reasoning_effort = "medium";
        soul = soulOf "assistant";
        secrets = paperclipKey "assistant";
        github.enable = withGithubToken;
        paperclipApi = { enable = true; readOnly = true; };
      };
    };
  };

  # The agents reach the Internet and this host, and nothing else on the LAN
  # unless it's listed in allow (modules/roles/agent-egress.nix).
  roles.agentEgress = {
    enable = true;
    users = map (name: "hermes-${name}") (lib.attrNames agents);
    allow = lib.optionalAttrs onWorkbench {
      # Only the agents whose terminal is there.
      workbench = {
        address = workbench;
        tcpPorts = [ 22 ];
        users = map (name: "hermes-${name}") (lib.attrNames (lib.filterAttrs (_: a: a.terminal.ssh != null) agents));
      };
    }
    # The lab tools' sources, only for the agents that have them.
    // lib.optionalAttrs (observe.proxmox != null) (lib.listToAttrs (lib.imap1 (i: url:
      lib.nameValuePair "proxmox-${toString i}" { address = hostOf url; tcpPorts = [ 8006 ]; users = observers; })
      observe.proxmox.urls))
    // lib.optionalAttrs (observe.beszel != null) {
      beszel = { address = dashboard; tcpPorts = [ 443 ]; users = observers; };
    }
    // lib.optionalAttrs (observe.kuma != null || observe.alerta != null) {
      # Kuma's status page and Alerta over the lab tunnel, and nothing else
      # there: Node-RED (1880) holds the Alerta key, and ntfy (8080) reaches
      # the phone.
      lab118 = {
        address = lab118;
        tcpPorts = lib.optional (observe.kuma != null) 3002 ++ lib.optional (observe.alerta != null) 5000;
        users = observers;
      };
    };
  };

  # The reviewer's verdict only means something if it can't change what it
  # reviews.
  agents.laneFallback.routing = routing.resolved;

  assertions = [ {
    assertion = routing.errors == [ ];
    message = "scripts/agents/routing.json: ${lib.concatStringsSep "; " routing.errors}.";
  } {
    assertion = lib.all (c: lib.elem c agents.reviewer.settings.approvals.deny) [ "git push*" "gh pr create*" "gh pr edit*" ];
    message = "agents: the reviewer must not be able to push or change pull requests (its extraDenyCommands).";
  } {
    # A review only catches what the writer's model misses if it comes
    # from another family.
    assertion = lib.all (w: familyOf agents.reviewer.model != familyOf agents.${w}.model) [ "engineer" "infra" ];
    message = "agents: the reviewer's model must come from another family than the engineer's and infra's (lanes).";
  } {
    assertion = lib.all (a: lib.all (e: e == "" || lib.elem e allowedEfforts)
      ([ (a.settings.agent.reasoning_effort or "") ] ++ lib.attrValues (a.settings.agent.reasoning_overrides or { })))
      (lib.attrValues agents);
    message = "agents: reasoning effort goes up to xhigh at most (${toString allowedEfforts}); max, ultra and persistent eat the plans.";
  } {
    # Their routines start on their own, so they may only read.
    assertion = lib.all (a: a.terminal.ssh == null && !(lib.elem "terminal" a.toolsets) && !(lib.elem "file" a.toolsets))
      [ agents.monitor agents.scout agents.assistant ];
    message = "agents: the monitor, the scout and the assistant must have no terminal or file tools.";
  } {
    # The evaluator's routines start on their own too. Its terminal is on
    # workbench, to run the lanes' pull requests, and it scores them, so it
    # mustn't be able to change them.
    assertion = lib.all (c: lib.elem c agents.evaluator.settings.approvals.deny)
      [ "git push*" "gh pr create*" "gh pr edit*" "gh pr merge*" ];
    message = "agents: the evaluator must not be able to push, open, change or merge pull requests (its extraDenyCommands).";
  } {
    # Others may read through it (paperclipApi.readOnly), not change things.
    assertion = lib.attrNames (lib.filterAttrs (_: a: a.paperclipApi.enable && !a.paperclipApi.readOnly) agents)
      == [ "evaluator" ];
    message = "agents: only the evaluator may change things through Paperclip's raw API; others get it read-only.";
  } {
    # The vault is everyone's or no one's; its socket isn't IP, so egress
    # needs nothing for it.
    assertion = lib.all (a: a.notes.enable == notes) (lib.attrValues agents);
    message = "agents: with the vault on for the agents, every agent has it (notes.enable), and with it off, none.";
  } {
    assertion = lib.all (a: a.address != lab118 || (lib.subtractLists [ 3002 5000 ] a.tcpPorts == [ ] && (a.udpPorts or [ ]) == [ ]))
      (lib.attrValues config.roles.agentEgress.allow);
    message = "agents: on lab118 the agents may reach only Kuma's status page (3002) and Alerta (5000).";
  } ];

  environment.systemPackages = [ hermesAgentCli ];
}
