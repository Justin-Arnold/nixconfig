# music: the home side of the lab's music stack on one NixOS VM.
#
# - Navidrome serves the library (./navidrome.nix).
# - slskd is the relay agent for the controller on Hetzner (./slskd.nix).
# - Explo makes discovery playlists from ListenBrainz (./explo.nix).
# - music-ingest tags what slskd downloads with beets and files it into the
#   library (./music-ingest.nix).
#
# The library is TrueNAS's Media share over NFS (./library.nix). Keeping
# everything on one host means beets' writes and Navidrome's folder watcher
# share one mount, and later *arr apps can move files within one
# filesystem. The part that faces the Soulseek network, slskd's controller,
# stays on Hetzner.
#
# Like the other lab VMs it can move between nodes: disk and cloud-init
# drive on nas-shared, an HA resource, a CPU model every node has
# (infra/terranix/hosts/music.nix). Its install, secrets, backups and the
# settings made by hand are in Justin's vault, 02. Areas/Homelab/Hosts/music.md.
{ config, lib, inputs, sops-nix, ... }:
let
  facts = import ./facts.nix;

  sopsFile = ../../secrets/hosts/music.yaml;
  haveSecrets = builtins.pathExists sopsFile;

  fw = config.networking.firewall;
  interfaceRules = lib.filterAttrs
    (_: i: i.allowedTCPPorts != [ ] || i.allowedUDPPorts != [ ] || i.allowedTCPPortRanges != [ ] || i.allowedUDPPortRanges != [ ])
    fw.interfaces;
  # The NixOS firewall always trusts the loopback interface.
  trustedInterfaces = lib.subtractLists [ "lo" ] fw.trustedInterfaces;

  # Every new connection to this host. Pangolin's Newt may reach Navidrome
  # and nothing else; then SSH and nginx are open to the LAN and the VPN.
  # slskd only connects out, to its controller, so nothing is open for it.
  inboundRules = ''
    ip saddr ${facts.pangolinNewt} tcp dport ${toString facts.navidromePort} accept comment "Pangolin's Newt to Navidrome"
    ip saddr ${facts.pangolinNewt} counter drop comment "Pangolin's Newt, anything else"
    ip saddr { ${lib.concatStringsSep ", " facts.allowedSources} } tcp dport { 22, 80, 443 } accept comment "the LAN and the VPN"
  '';
in
{
  imports =
    lib.optional (builtins.pathExists ./hardware-configuration.nix) ./hardware-configuration.nix
    ++ [
      inputs.disko.nixosModules.disko
      ./disko.nix
      ./library.nix
      ./navidrome.nix
      ./slskd.nix
      ./explo.nix
      ./music-ingest.nix
      ./endpoints.nix
      ./backup.nix
      ../../modules/common
      ../../modules/profiles/server.nix
      ../../modules/platforms/nixos
      ../../modules/roles/sqlite-backup.nix
      ../../modules/roles/beszel-agent.nix

      sops-nix.nixosModules.sops
    ];

  systemProfile = {
    hostname = "music";
    stateVersion = "26.05";
    isServer = true;
  };

  # The Proxmox bootstrap template clones in as scsi0, which the guest sees
  # as /dev/sda.
  boot.loader.grub.devices = lib.mkForce [ "/dev/sda" ];

  # The MAC is fixed in Terraform; OPNsense keeps a DHCP reservation for it,
  # so the address survives migration and HA recovery, and the NFS exports
  # can name it.
  networking.useDHCP = lib.mkDefault true;

  profiles.server = {
    # Upgrades are deliberate: nix flake update + nix run .#switch.
    autoUpgrade.enable = false;
  };

  # No Home Manager user environment: keeps the closure small and the host
  # independent of user-tool downloads.
  home-manager.users = lib.mkForce { };

  ############################################################
  ## Network
  ############################################################
  # Nothing is open to every source; inboundRules says who reaches what.
  # Forced empty because profiles.server opens 22 to everyone, and so would
  # any module's openFirewall: those openings are dropped here, and a new one
  # has to be written into inboundRules.
  networking.nftables.enable = true;
  networking.firewall.allowedTCPPorts = lib.mkForce [ ];
  networking.firewall.extraInputRules = inboundRules;

  services.openssh.settings.AllowUsers = [ config.systemProfile.username ];

  ############################################################
  ## Users and secrets (SOPS, host-scoped key)
  ############################################################
  # justin is key-only; root has a password for the Proxmox console only
  # (SSH root login is off).
  users.mutableUsers = false;
  users.users.root.hashedPasswordFile = config.sops.secrets."root/console-password-hash".path;

  sops = {
    # Until secrets/hosts/music.yaml exists the host still evaluates, with a
    # warning, and `nix run .#install` refuses to install it. The path goes in
    # as a string then, since Nix can't copy a missing file to the store.
    defaultSopsFile = if haveSecrets then sopsFile else toString sopsFile;
    validateSopsFiles = haveSecrets;
    # Dedicated host identity, installed by `nix run .#install` with
    # HOST_AGE_KEY_FILE. The operator key is never copied to this host.
    age.keyFile = "/var/lib/sops-nix/key.txt";
    age.sshKeyPaths = [ ];
    gnupg.sshKeyPaths = [ ];

    secrets."root/console-password-hash".neededForUsers = true;
  };

  warnings = lib.optional (!haveSecrets) ''
    music: secrets/hosts/music.yaml doesn't exist yet, so this host can't be
    installed. Generate the host age key, add its recipient to .sops.yaml,
    create the file with sops and `git add` it
    (02. Areas/Homelab/Hosts/music.md in Justin's vault, "Secrets").
  '';

  ############################################################
  ## Monitoring
  ############################################################
  # Reports to the Beszel hub on the dashboard VM.
  roles.beszelAgent = {
    enable = true;
    tokenSecret = "beszel/agent-token";
  };

  ############################################################
  ## Guards
  ############################################################
  # The exposure policy: the build fails if any of these stops holding.
  assertions = [
    {
      # allowedTCPPorts is forced empty above; the rest isn't.
      assertion = config.networking.nftables.enable && fw.allowedUDPPorts == [ ]
        && fw.allowedTCPPortRanges == [ ] && fw.allowedUDPPortRanges == [ ];
      message = "music: nothing is open to every source (got UDP ${toString fw.allowedUDPPorts} and port ranges); openings go in inboundRules.";
    }
    {
      assertion = interfaceRules == { } && trustedInterfaces == [ ];
      message = "music: no per-interface firewall openings or trusted interfaces (got ${toString (lib.attrNames interfaceRules ++ trustedInterfaces)}).";
    }
    {
      # Any other rule in extraInputRules is a new opening.
      assertion = fw.extraInputRules == inboundRules;
      message = "music: the firewall lets Pangolin's Newt (${facts.pangolinNewt}) reach only Navidrome, and TCP 22, 80 and 443 from ${toString facts.allowedSources}, nothing else.";
    }
    {
      assertion = !config.services.openssh.settings.PasswordAuthentication
        && !config.services.openssh.settings.KbdInteractiveAuthentication
        && config.services.openssh.settings.PermitRootLogin == "no";
      message = "music: SSH is key-only, without root.";
    }
  ];
}
