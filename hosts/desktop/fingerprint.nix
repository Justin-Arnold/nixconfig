{ config, lib, pkgs, ... }:
let
  inherit (config.systemProfile) username;
  inherit (config.security.pam) services;

  # VeriMark Desktop 2.0 (047d:8228) uses a different storage format and
  # capture sequence. Drop this pin once nixpkgs includes libfprint !663.
  # https://gitlab.freedesktop.org/libfprint/libfprint/-/merge_requests/663
  libfprint = pkgs.libfprint.overrideAttrs (old: {
    src = pkgs.fetchFromGitLab {
      domain = "gitlab.freedesktop.org";
      owner = "magnusoverli";
      repo = "libfprint";
      rev = "b44749d56c02f6cf36337986924f6e7ed47a9600";
      hash = "sha256-xKpn+LFgmkGRH9Gmvyj+NNX/n4jZVzwXR4kNnVAhzh0=";
    };
    patches = (old.patches or [ ]) ++ [ ./kensington-adaptive.patch ];
  });

  # A missed scan gets another try. Leaving the reader alone still gives
  # a password prompt after seven seconds at login, sudo and polkit.
  scan = {
    timeout = 7;
    max-tries = 5;
  };
in
{
  services.fprintd = {
    enable = true;
    package = pkgs.fprintd.override { inherit libfprint; };
    # Opt in below. Leave console login, su and other PAM consumers alone.
    enablePam = false;
  };

  # Experimental Realtek 05/11 after a successful single-print verification.
  # With one enrollment fprintd verifies it even when PAM requests "any".
  # Remove this setting to stop future updates without replacing the driver.
  systemd.services.fprintd.environment.FP_KENSINGTON_UPDATE_TEMPLATE = "1";

  security.pam.services = {
    # greetd delegates to login and has no default fprintd rule of its own.
    greetd.rules.auth.fprintd = {
      order = services.greetd.rules.auth.login.order - 10;
      control = "sufficient";
      modulePath = "${config.services.fprintd.package}/lib/security/pam_fprintd.so";
      settings = scan;
    };

    polkit-1 = {
      fprintAuth = true;
      rules.auth.fprintd.settings = scan;
    };
    sudo = {
      fprintAuth = true;
      # Skip the scan for sudo without a terminal. A process with its own
      # pseudo-terminal can still ask, so check the prompt before touching.
      rules.auth = {
        terminal = {
          order = services.sudo.rules.auth.fprintd.order - 10;
          control = "[success=ignore default=1]";
          modulePath = "${config.security.pam.package}/lib/security/pam_succeed_if.so";
          args = [ "quiet" "tty" "notin" ":unknown" ];
        };
        fprintd.settings = scan;
      };
    };

    # This reader stops waiting after 30 seconds. Start a scan on an empty
    # Enter when returning to the desk. A correct password unlocks immediately.
    hyprlock = {
      fprintAuth = true;
      rules.auth.fprintd = {
        order = lib.mkForce (services.hyprlock.rules.auth.unix.order + 10);
        settings = scan;
      };
    };
  };

  programs._1password-gui.polkitPolicyOwners = [ username ];
  home-manager.users.${username} = {
    imports = [ ../../home/apps/hyprlock.nix ];
    services.hyprpolkitagent.enable = true;
    # Handle manual lock requests without adding the laptop's idle timers.
    services.hypridle = {
      enable = true;
      settings.general.lock_cmd = "pidof hyprlock || hyprlock";
    };
  };
}
