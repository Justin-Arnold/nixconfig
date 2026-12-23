{ pkgs, lib, config, ... }:

let
  cfg = config.modules.apps.onepassword;
in
{
  options.modules.apps.onepassword = {
    enable = lib.mkEnableOption "1Password and 1Password GUI";
    
    polkit = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = ''
          Whether to enable polkit integration for 1Password.
          Required for CLI integration and system authentication on some desktop environments.
        '';
      };
    };
  };

  config = lib.mkMerge [
    (lib.mkIf cfg.enable {
      programs._1password.enable = true;

      programs._1password-gui = {
        enable = true;
      };
    })

    (lib.mkIf (cfg.enable && pkgs.stdenv.hostPlatform.isLinux) {
      # The app only talks to the browser extension in browsers it knows, and
      # Zen isn't one: without this list, 1Password's BrowserSupport log says
      # Zen "isn't a supported browser" and the extension in Zen can't fill
      # from the unlocked app. Each line is a browser's executable name (Zen's
      # is `zen`). 1Password wants the file owned by root with mode 0755, so
      # it's copied into /etc rather than linked from the store.
      environment.etc."1password/custom_allowed_browsers" = {
        text = ''
          zen
        '';
        mode = "0755";
      };
    })
  ];


    # (lib.mkIf (cfg.enable && cfg.polkit.enable && pkgs.stdenv.hostPlatform.isLinux) {
    #   # Only enable polkit and related services on Linux hosts.
    #   security.polkit.enable = true;

    #   systemd.user.services.polkit-gnome-authentication-agent-1 = {
    #     description = "polkit-gnome-authentication-agent-1";
    #     wantedBy = [ "graphical-session.target" ];
    #     wants = [ "graphical-session.target" ];
    #     after = [ "graphical-session.target" ];
    #     serviceConfig = {
    #       Type = "simple";
    #       ExecStart = "${pkgs.polkit_gnome}/libexec/polkit-gnome-authentication-agent-1";
    #       Restart = "on-failure";
    #       RestartSec = 1;
    #       TimeoutStopSec = 10;
    #     };
    #   };
    # })

}
