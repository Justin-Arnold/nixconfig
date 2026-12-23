# The coding CLIs Justin works alongside on this machine ("pair mode"):
# Claude Code, Antigravity (agy) and Grok Build, each signed in to his own
# plan. Codex is in codex.nix. They read the same instructions (the repo's
# AGENTS.md, and the vault pointer in obsidian.nix), and Claude Code, Codex
# and agy share one MCP list, programs.mcp.servers.
#
# With agentClis.paperclip.enable, that list has Paperclip in it, so any of
# them can read an issue and comment on it. It uses a board key, so it acts
# as Justin: an agent's key can only make changes inside one of its runs.
# Make the key before the first switch that turns it on, or sops-nix has
# nothing to put there:
#   scripts/agents/paperclip-board-key.py cli
# Grok Build doesn't read programs.mcp, so add it there once by hand:
#   grok mcp add paperclip -- paperclip-mcp
{ config, lib, pkgs, ... }:
let
  cfg = config.agentClis;

  sharedSkills = {
    qa-swarm = ../skills/qa-swarm;
  };

  # Paperclip's own MCP server, the release the agents use.
  paperclipMcpServer = pkgs.callPackage ../../modules/roles/hermes-agents/paperclip-mcp/package.nix { };

  # Upstream's entry point, not the agents' run-id.mjs: that one ties a
  # change to an agent's run, and a board key has none.
  paperclipMcp = pkgs.writeShellApplication {
    name = "paperclip-mcp";
    runtimeInputs = [ pkgs.curl pkgs.jq ];
    text = ''
      PAPERCLIP_API_URL=${cfg.paperclip.url}
      PAPERCLIP_API_KEY="$(< ${config.sops.secrets."paperclip/cli-board-key".path})"
      export PAPERCLIP_API_URL PAPERCLIP_API_KEY

      # A board key sees every company, so the tools would ask for one each
      # time. Default to the lab's. The key goes to curl on stdin, not argv.
      if [[ -z "''${PAPERCLIP_COMPANY_ID:-}" ]]; then
        PAPERCLIP_COMPANY_ID="$(
          printf 'Authorization: Bearer %s\n' "$PAPERCLIP_API_KEY" \
            | curl -fsS -m 10 -H @- "$PAPERCLIP_API_URL/api/companies" \
            | jq -r --arg prefix ${cfg.paperclip.issuePrefix} '.[] | select(.issuePrefix == $prefix) | .id'
        )" || PAPERCLIP_COMPANY_ID=""
        export PAPERCLIP_COMPANY_ID
      fi

      exec ${lib.getExe pkgs.nodejs} ${paperclipMcpServer}/lib/node_modules/@paperclipai/mcp-server/dist/stdio.js
    '';
  };
in
{
  options.agentClis.paperclip = {
    enable = lib.mkEnableOption "Paperclip's MCP server in the coding CLIs, with the board key in secrets/secrets.yaml";
    url = lib.mkOption {
      type = lib.types.str;
      default = "https://paperclip.servicestack.xyz";
      description = "Paperclip's address.";
    };
    issuePrefix = lib.mkOption {
      type = lib.types.str;
      default = "LAB";
      description = "The company whose issue prefix this is becomes the tools' default.";
    };
  };

  config = lib.mkMerge [
    {
      programs.codex.skills = sharedSkills;

      programs.claude-code = {
        enable = true;
        package = pkgs.claude-code;
        enableMcpIntegration = true;
        skills = sharedSkills;
      };

      # Merged into agy's own files, which it writes to as well.
      programs.antigravity-cli = {
        enable = true;
        mutableSettings = true;
        enableMcpIntegration = true;
      };

      home.packages = [ pkgs.grok-build ];
    }

    (lib.mkIf cfg.paperclip.enable {
      sops.secrets."paperclip/cli-board-key".sopsFile = ../../secrets/secrets.yaml;

      programs.mcp = {
        enable = true;
        servers.paperclip.command = lib.getExe paperclipMcp;
      };

      # On PATH too, for Grok Build's `grok mcp add`.
      home.packages = [ paperclipMcp ];
    })
  ];
}
