# Use the desktop's checkout and Codex history from either client. The normal
# codex command stays local for offline work and platform-specific builds.
{ lib, osConfig, pkgs, ... }:
let
  desktop = import ../../../hosts/desktop/facts.nix;
  knownHosts = pkgs.writeText "desktop-known-hosts" "desktop,${desktop.address} ${desktop.sshHostKey}\n";
  isDesktop = osConfig.systemProfile.hostname == "desktop";
  darwin = pkgs.stdenv.hostPlatform.isDarwin;
in
{
  imports = [ ../codex.nix ];

  programs.ssh = {
    enable = true;
    enableDefaultConfig = false;
    # The app discovers literal aliases in ~/.ssh/config. Use the same pin
    # for the alias and the address, including connections over the VPN.
    settings.desktop = {
      header = "Host desktop ${desktop.address}";
      HostName = desktop.address;
      User = osConfig.systemProfile.username;
      StrictHostKeyChecking = "yes";
      UserKnownHostsFile = "${knownHosts}";
      ForwardAgent = false;
      ServerAliveInterval = 30;
      ServerAliveCountMax = 3;
      ConnectTimeout = 10;
    };
    # When Home Manager first takes over ~/.ssh/config on the Mac it saves
    # the old file beside it. Keep its other hosts and defaults working.
    settings.previous = lib.mkIf darwin {
      header = "Host * !desktop !${desktop.address}";
      Include = "config.${osConfig.home-manager.backupFileExtension}";
    };
  };

  home.packages = [
    (pkgs.writeShellApplication {
      name = "desktop-codex";
      runtimeInputs = [ pkgs.openssh ] ++ lib.optional (!darwin) pkgs.xdg-utils;
      runtimeEnv = {
        DESKTOP_LOCAL = lib.boolToString isDesktop;
        DESKTOP_OPEN = if darwin then "/usr/bin/open" else "xdg-open";
      };
      text = builtins.readFile ./desktop-codex.sh;
    })
  ];
}
