# Claude Code's machine-wide settings, which win over anything in a user's
# own ~/.claude. They stop it signing my commits and pull requests: no
# Co-Authored-By trailer, no "Generated with Claude Code" line. And they keep
# sessions for ten years, not 30 days, now the desktop holds them for every
# computer. There's no "never" (0 is refused).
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
      cleanupPeriodDays = 3650;
    };
  };
}
