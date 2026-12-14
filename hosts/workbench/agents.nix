# The agents that work on this host, and what they work with.
#
# Each Hermes instance with an ssh terminal logs in from the agents VM as
# agent-<name>. Its key works only from that VM and allows no forwarding, pty
# or ~/.ssh/rc, and sshd says the same for every agent-* user. Commands run as
# that user: a home only it can read, no sudo, rootless Podman, and the same
# egress filter as on agents (the Internet, nothing in the LAN). Nix's build
# users are filtered too, since they fetch sources for the agents' builds.
#
# The harness agents are agent-claude, agent-codex, agent-grok,
# agent-designer (Claude Code again, reviewing UI work) and agent-antigravity:
# Paperclip itself logs in from its container on the agents VM, one SSH
# environment each, ships the issue's worktree to ~/paperclip and runs the
# vendor's CLI there. Each of these users holds its own vendor's login in its
# home (~/.claude, ~/.codex, ~/.grok, ~/.gemini), on Justin's plan, and
# nothing else's, so a run can't read another vendor's login. It can read its
# own: that's the price of running the plan's CLI here. Paperclip relays the
# run's API calls back over the same SSH connection, so the egress filter
# stays as it is.
#
# On GitHub the agents push as one machine account with a classic token,
# repo scope only. Fine-grained tokens can't act on repos where the account
# is only a collaborator, and without the workflow scope GitHub refuses any
# push that touches .github/workflows. Rulesets on the repos keep every
# branch except agent/** out of its reach. The token is readable by the
# agents group, through git's credential helper and the gh wrapper.
{ config, lib, pkgs, inputs, ... }:
let
  cfg = config.workbench;
  agentsVm = "10.0.0.152";

  userOf = name: "agent-${name}";
  homeOf = name: "/home/${userOf name}";
  names = lib.attrNames cfg.agents;
  github = cfg.github;
  tokenPath = config.sops.secrets."github/token".path;

  credentialHelper = pkgs.writeShellScript "git-credential-github-token" ''
    # git asks with "get"; anything else (store, erase) is a no-op.
    [ "$1" = get ] || exit 0
    cat >/dev/null
    printf 'username=%s\npassword=%s\n' ${lib.escapeShellArg github.login} "$(cat ${tokenPath})"
  '';

  gh = pkgs.writeShellScriptBin "gh" ''
    export GH_TOKEN GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1
    GH_TOKEN=$(cat ${tokenPath})
    exec ${lib.getExe pkgs.gh} "$@"
  '';

  inherit (import ./scripts.nix { inherit pkgs; }) agentWorktree agentReview agyPaperclip pageShots siteCheck pageFilm playwrightPython pruneWorktrees;
  # For the agents that build or review UI, to look at what they made.
  browser = [ pageShots siteCheck pageFilm playwrightPython ];
  skills = import ./skills.nix { inherit pkgs; };
  # One UI skill per agent, so a run can't mix two. Each has the one it did
  # best with in the Phyle site bake-off: Claude Code came first with
  # ui-ux-pro-max (once told to load it, which agent.md now says), Codex
  # second with frontend-design. The Designer keeps frontend-design.
  uiSkill = name: { ${name} = skills.${name}; };
in
{
  options.workbench = {
    agents = lib.mkOption {
      type = lib.types.attrsOf (lib.types.submodule {
        options = {
          uid = lib.mkOption {
            type = lib.types.int;
            description = "uid and gid of agent-<name>.";
          };
          publicKey = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = ''
              The public half of the key it logs in with, in
              secrets/hosts/agents.yaml: hermes/<name>/ssh-key for a Hermes
              agent, paperclip/environments/<name>/ssh-key for one Paperclip
              runs. Until it's set the user exists but can't log in.
            '';
          };
          paperclip = lib.mkOption {
            type = lib.types.bool;
            default = false;
            description = ''
              Paperclip runs this agent's CLI here over SSH, in ~/paperclip
              (the environment's remoteWorkspacePath in
              scripts/agents/paperclip-spec.json).
            '';
          };
          packages = lib.mkOption {
            type = lib.types.listOf lib.types.package;
            default = [ ];
            description = "What only this user gets on its PATH, like its vendor's CLI.";
          };
          skillsDir = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "Where its CLI looks for the user's own skills, under its home.";
          };
          skills = lib.mkOption {
            type = lib.types.attrsOf lib.types.package;
            default = { };
            description = "Skills linked into skillsDir, by name, from hosts/workbench/skills.nix.";
          };
        };
      });
      default = { };
      description = "Agents that log in here, by their name on the agents VM.";
    };

    github = lib.mkOption {
      type = lib.types.nullOr (lib.types.submodule {
        options = {
          login = lib.mkOption { type = lib.types.str; };
          email = lib.mkOption {
            type = lib.types.str;
            description = "The account's noreply address, <id>+<login>@users.noreply.github.com.";
          };
        };
      });
      default = null;
      description = ''
        The machine account the agents push as. Its token goes in
        secrets/hosts/workbench.yaml as github/token. Until it's set, agents
        can only clone public repos.
      '';
    };
  };

  config = {
    # uids mirror the Hermes instances' (3202 there, 3302 here).
    workbench.agents = {
      engineer = { uid = 3302; publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOc8FUXO9eZx+gHjhspUd9TkuQjY6EmV6hQO8PtdszlQ hermes-engineer@agents"; };
      reviewer = { uid = 3304; publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIsKmq7E0NybXkmvaJitV2vUqY+aySmkVnYd1tL3+QJS hermes-reviewer@agents"; };
      infra = { uid = 3305; publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAII6+doCJGGnlBkECECWRuJ5o0WDMM2cPbN9Dp7BGfvF8 hermes-infra@agents"; };
      # Scores the lanes' pull requests with lane-eval, whose checks run on
      # Node like the tasks.
      evaluator = {
        uid = 3307;
        publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIINWvaW+Y/KOlnDE+TDbfFTVt3EJ2myz+F0FYJRraYvJ hermes-evaluator@agents";
        packages = [ (pkgs.callPackage ../../scripts/agents/lane-eval/package.nix { }) pkgs.nodejs ];
      };

      # Paperclip's harness agents. Paperclip's bridge for the run's API
      # calls needs node, and its workspace transfers need git and tar, which
      # every user has.
      claude = {
        uid = 3311;
        paperclip = true;
        publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBVjskQXbXJKfQmngMV5VeXS54ounZqaWIn5OdDHN5ZQ paperclip-claude@agents";
        packages = [ pkgs.claude-code pkgs.nodejs ] ++ browser;
        skillsDir = ".claude/skills";
        skills = uiSkill "ui-ux-pro-max";
      };
      codex = {
        uid = 3312;
        paperclip = true;
        publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHqYyG60g/mzP4GN4x8+FKaC2OQWNSvkUG/C+bTPVo7r paperclip-codex@agents";
        # Not nixpkgs' codex: OpenAI only offers GPT-6.3 Astra to 0.177.1 and
        # newer.
        packages = [ inputs.codex-cli-nix.packages.${pkgs.stdenv.hostPlatform.system}.default pkgs.nodejs ] ++ browser;
        # Its CODEX_HOME is /paperclip/agent-codex/.codex, a link to this one.
        skillsDir = ".codex/skills";
        skills = uiSkill "frontend-design";
      };
      grok = {
        uid = 3313;
        paperclip = true;
        publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICIPjOFQJ9LVrf22kNcBa23l/V8x0FhNPJ4cYqaD+Skf paperclip-grok@agents";
        packages = [ pkgs.grok-build pkgs.nodejs ];
      };
      # Reviews how UI work looks and works, in the design stage before the
      # code review. Its own user and login, so its runs never wait on
      # Claude Code's.
      designer = {
        uid = 3314;
        paperclip = true;
        publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBDYw6pIE2A12MkVH9VSpiZAMgG7Mr4RX4SzgOq10XrK paperclip-designer@agents";
        packages = [ pkgs.claude-code pkgs.nodejs ] ++ browser;
        skillsDir = ".claude/skills";
        skills = uiSkill "frontend-design";
      };
      # Antigravity's CLI (agy), on Justin's Google login. Paperclip runs it
      # with its Gemini adapter, through agyPaperclip (agy-paperclip.py says
      # why). Only takes issues assigned by hand for now.
      antigravity = {
        uid = 3315;
        paperclip = true;
        publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDlxpbg3ARAg7/4dRD8yTWbjb/gDk8D1tP3r1GHqWKx0 paperclip-antigravity@agents";
        # agy on its own too, to sign in with.
        packages = [ agyPaperclip pkgs.antigravity-cli pkgs.nodejs ] ++ browser;
        # Not ~/.gemini/skills: Paperclip deletes that folder on every run
        # and copies its own skills in. agy reads ~/.agents/skills too.
        skillsDir = ".agents/skills";
        skills = uiSkill "frontend-design";
      };
    };
    workbench.github = {
      login = "flickering-text-387";
      email = "351970363+flickering-text-387@users.noreply.github.com";
    };

    warnings =
      lib.optional (github == null)
        "workbench: no GitHub machine account yet (workbench.github in hosts/workbench/agents.nix), so agents can't push."
      ++ map (name: "workbench: agent-${name} has no ssh key yet, so it can't log in.")
        (lib.filter (name: cfg.agents.${name}.publicKey == null) names);

    users.groups = { agents.gid = 3300; }
      // lib.mapAttrs' (name: a: lib.nameValuePair (userOf name) { gid = a.uid; }) cfg.agents;
    users.users = lib.mapAttrs' (name: a: lib.nameValuePair (userOf name) {
      isNormalUser = true;
      uid = a.uid;
      group = userOf name;
      extraGroups = [ "agents" ];
      # For rootless Podman.
      autoSubUidGidRange = true;
      openssh.authorizedKeys.keys = lib.optional (a.publicKey != null) ''restrict,from="${agentsVm}" ${a.publicKey}'';
      inherit (a) packages;
    }) cfg.agents;

    # Hermes' terminal starts in ~/work; agent-worktree puts worktrees there.
    # Paperclip copies the worktree to ~/paperclip/.paperclip-runtime/runs/<run>
    # for every run and leaves it there, so a week-old one goes.
    systemd.tmpfiles.rules = map (name: "d ${homeOf name}/work 0700 ${userOf name} ${userOf name} - -") names
      ++ lib.concatMap (name: [
        "d ${homeOf name}/paperclip 0700 ${userOf name} ${userOf name} - -"
        "e ${homeOf name}/paperclip/.paperclip-runtime/runs - - - 7d"
      ]) (lib.filter (name: cfg.agents.${name}.paperclip) names)
      # Paperclip 2026.1207 won't start a Codex run anywhere until it finds a
      # Codex login on its own server, unless the agent names its own
      # CODEX_HOME. Then it only makes that folder on the server, and uses the
      # one here. /home isn't writable in its container and /paperclip is, so
      # the Codex agent's CODEX_HOME is /paperclip/agent-codex/.codex, which
      # here is a link to its login.
      ++ lib.optionals (cfg.agents ? codex && cfg.agents.codex.paperclip) [
        "d /paperclip 0755 root root - -"
        "d /paperclip/agent-codex 0700 agent-codex agent-codex - -"
        "L+ /paperclip/agent-codex/.codex - - - - ${homeOf "codex"}/.codex"
      ]
      # Skills from the store, one link each. Paperclip puts its own skills
      # in the same folder for each run, and only touches those. A skill of
      # skills.nix the agent no longer gets is unlinked, so changing an
      # agent's skill swaps one for the other.
      ++ lib.concatMap (name:
        let
          a = cfg.agents.${name};
          dir = "${homeOf name}/${a.skillsDir}";
        in [
          "d ${dirOf dir} 0755 ${userOf name} ${userOf name} - -"
          "d ${dir} 0755 ${userOf name} ${userOf name} - -"
        ] ++ lib.mapAttrsToList (skill: pkg: "L+ ${dir}/${skill} - - - - ${pkg}") a.skills
        ++ map (skill: "r ${dir}/${skill}") (lib.subtractLists (lib.attrNames a.skills) (lib.attrNames skills))
      ) (lib.filter (name: cfg.agents.${name}.skills != { }) names);

    assertions = map (name: {
      assertion = cfg.agents.${name}.skills == { } || cfg.agents.${name}.skillsDir != null;
      message = "workbench: agent-${name} has skills but no skillsDir to put them in.";
    }) names;

    services.openssh.settings.AllowUsers = [ config.systemProfile.username ] ++ map userOf names;
    services.openssh.extraConfig = ''
      Match User agent-*
        AllowAgentForwarding no
        AllowTcpForwarding no
        AllowStreamLocalForwarding no
        X11Forwarding no
        PermitTunnel no
        PermitTTY no
        PermitUserRC no
    '';

    roles.agentEgress = {
      enable = true;
      users = map userOf names;
      groups = [ "nixbld" ];
      # Paperclip passes Claude Code's and Codex's API calls back over their
      # SSH session, but its Grok adapter (2026.1207) doesn't, so Grok Build
      # calls Paperclip's API itself. Only the agents VM's web port, and only
      # for that user.
      allow = lib.optionalAttrs (cfg.agents ? grok && cfg.agents.grok.paperclip) {
        paperclip = { address = agentsVm; tcpPorts = [ 443 ]; users = [ (userOf "grok") ]; };
      };
    };

    # The browser draws pages with the system's fonts where a site brings
    # none, so give it the usual ones rather than only the terminal font.
    fonts.enableDefaultPackages = true;

    # Rootless only: no Docker-compatible socket, nothing running as root.
    virtualisation.podman.enable = true;
    # nixpkgs opens DNS (port 53) on every podman interface by default.
    # Podman here is rootless, so its networks never touch the host's
    # interfaces; it stays shut and workbench's firewall guard still holds.
    virtualisation.podman.dns.openFirewall = false;

    sops.secrets = lib.mkIf (github != null) {
      "github/token" = {
        group = "agents";
        mode = "0440";
      };
    };

    programs.git = {
      enable = true;
      config = {
        # `git push` sends a branch to the branch of the same name, made on
        # the first push.
        push = { default = "current"; autoSetupRemote = true; };
        init.defaultBranch = "main";
      } // lib.optionalAttrs (github != null) {
        user = { name = github.login; inherit (github) email; };
        credential."https://github.com".helper = "${credentialHelper}";
      };
    };

    # Claude Code signs its commits with a Co-Authored-By trailer and its pull
    # requests with a "Generated with Claude Code" line unless told not to.
    # Managed settings, so it holds for every user here, whatever their own
    # ~/.claude says. harness/agent.md asks every vendor for the same.
    environment.etc."claude-code/managed-settings.json".text = builtins.toJSON {
      attribution = { commit = ""; pr = ""; };
    };

    environment.systemPackages = [ agentWorktree agentReview pkgs.gnumake pkgs.file pkgs.tree pkgs.unzip ]
      ++ lib.optional (github != null) gh;

    # Worktrees nobody touched for two weeks go, when everything in them is
    # committed and on GitHub.
    systemd.services.prune-worktrees = {
      description = "Remove the agents' finished worktrees";
      serviceConfig.Type = "oneshot";
      path = [ pkgs.util-linux ];
      script = lib.concatMapStringsSep "\n" (name: ''
        runuser -u ${userOf name} -- env HOME=${homeOf name} ${lib.getExe pruneWorktrees} ${homeOf name} 14
      '') names;
    };
    systemd.timers.prune-worktrees = {
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "daily";
        Persistent = true;
        RandomizedDelaySec = "1h";
      };
    };
  };
}
