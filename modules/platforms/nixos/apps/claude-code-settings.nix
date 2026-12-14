# Claude Code's machine-wide settings, which win over anything in a user's
# own ~/.claude. For now they only stop it signing my commits and pull
# requests: no Co-Authored-By trailer, no "Generated with Claude Code" line.
{ lib, config, ... }:

let
  cfg = config.modules.apps.claude-code-settings;
in {
  options.modules.apps.claude-code-settings = {
    enable = lib.mkOption {
      type = lib.types.bool;
      # Everywhere the desktop role brings Claude Code (home/apps/agent-clis.nix).
      default = config.systemProfile.hasGui;
      description = "Claude Code's managed settings, in /etc/claude-code.";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.etc."claude-code/managed-settings.json".text = builtins.toJSON {
      attribution = { commit = ""; pr = ""; };
    };
  };
}
