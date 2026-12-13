{ config, pkgs, self, home-manager, sops-nix, zen-browser, inputs, ... }:

{
  imports =
    [ 
      ./hardware-configuration.nix
      ../../modules/common
      ../../modules/platforms/nixos
      ../../modules/profiles/desktop.nix
      ../../modules/roles/docker.nix
    ];

  ############################################################
  ## System Profile
  ############################################################
  systemProfile = {
    hostname = "desktop";
    stateVersion = "24.05";
    hasGui = true;
    forCglt = true;

    # Ultrawide in the middle, DualUps on the sides
    displays = [
      {
        name = "center";
        output = "desc:LG Electronics LG ULTRAWIDE 404NTAB6S472";
        position = "0x0";
        scale = "1";
        wallpaper = "center";
      }
      {
        name = "left";
        output = "desc:LG Electronics LG SDQHD 301NTTQ2C937";
        position = "-2048x-300";
        scale = "1.25";
        wallpaper = "left";
      }
      {
        name = "right";
        output = "desc:LG Electronics LG SDQHD 303NTSUCB374";
        position = "3440x-400";
        scale = "1.25";
        wallpaper = "right";
      }
    ];
    workspaceGroups = [
      { name = "center"; display = "center"; workspaces = [ 1 2 3 ]; }
      { name = "left"; display = "left"; workspaces = [ 4 5 6 ]; }
      { name = "right"; display = "right"; workspaces = [ 7 8 9 ]; }
    ];
  };

  ############################################################
  ## Boot Configuration
  ############################################################
  boot.loader.timeout = 5;
  boot.kernelPackages = pkgs.linuxPackages_latest;

  # Claude Cowork uses the KVM support from hardware-configuration.nix.
  boot.kernelModules = [ "vhost_vsock" ];
  users.users.${config.systemProfile.username}.extraGroups = [ "kvm" ];
  # Claude probes these paths directly when preparing its QEMU guest.
  systemd.tmpfiles.rules = [
    "L+ /usr/share/OVMF/OVMF_CODE_4M.fd - - - - ${pkgs.OVMF.firmware}"
    "L+ /usr/share/OVMF/OVMF_VARS_4M.fd - - - - ${pkgs.OVMF.variables}"
    "L+ /usr/libexec/virtiofsd - - - - ${pkgs.virtiofsd}/bin/virtiofsd"
  ];

  # Networking, login and audio are in modules/profiles/desktop.nix
  #services.xserver.enable = true;
  #services.xserver.displayManager.gdm.enable = true;
  #services.xserver.desktopManager.gnome.enable = true;

  ##############################################################
  ## Audio
  ##############################################################
  # Clips on Super + F1 … F9, into the "Mic + Soundboard" input for game chat
  # (modules/roles/soundboard.nix). The mic is the Scarlett's input 1.
  roles.soundboard = {
    enable = true;
    mic = "alsa_input.usb-Focusrite_Scarlett_Solo_4th_Gen_S1U6GUK3685B79-00.HiFi__Mic1__source";
  };

  ##############################################################
  ## Steam
  ##############################################################
  programs.steam = {
    enable = true;
    extraCompatPackages = [
      pkgs.proton-ge-bin
    ];
    remotePlay.openFirewall = true; # Open ports in the firewall for Steam Remote Play
    localNetworkGameTransfers.openFirewall = true; # Open ports in the firewall for Steam Local Network Game Transfers
  };

  # World of Warcraft, through Battle.net under the same Proton-GE.
  modules.apps.battlenet.enable = true;
  # WoW's addons, from CurseForge and the other addon sites.
  modules.apps.wowup-cf.enable = true;
  # Elder Scrolls Online's addons, from ESOUI.
  modules.apps.minion.enable = true;

  ##############################################################
  ## Development
  ##############################################################
  # Satchel's local PHP app and MySQL run in Docker Compose, started by
  # `pnpm run satchel start` from the CGLT monorepo's dev shell.
  roles.docker = {
    enable = true;
    # A workstation, not a host Dockhand manages.
    dockhandManaged.enable = false;
  };

  ##############################################################
  ## Apps
  ##############################################################
  # For the lab's Jellyfin, at https://jellyfin.lab118.xyz.
  modules.apps.jellyfin-desktop.enable = true;
  # Where the lab's agents reach Justin (board-bridge and the concierge).
  modules.apps.telegram-desktop.enable = true;
  # Remaps the keyboard. Zen can't do it at usevia.app, having no WebHID.
  modules.apps.via.enable = true;
  # Dual-pane file managers with saved remote connections, on trial.
  modules.apps.dolphin.enable = true;
  modules.apps.phyle.enable = true;

  ##############################################################
  ## Home Manager Configuration
  ##############################################################
  home-manager.users.justin = { ... }: {
    home.packages = [ pkgs.qemu_kvm ];
    imports = [ 
      ../../home/roles/provisioning-runner.nix
    ];
    # Paperclip in the coding CLIs (home/apps/agent-clis.nix).
    agentClis.paperclip.enable = true;
  };
}
