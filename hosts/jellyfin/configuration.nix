# jellyfin: the lab's film and TV server, with an iGPU for transcoding.
#
# - Jellyfin, with its GPU drivers and transcoding settings (./jellyfin.nix).
# - The films and series are TrueNAS's Media share, read-only over NFS
#   (./media.nix).
# - nginx serves jellyfin.lab118.xyz to the LAN and the VPN (./endpoints.nix).
# - Nightly backups of its database and settings (./backup.nix).
#
# The VM (infra/terranix/hosts/jellyfin.nix) runs on proxmox10 with its Iris
# Xe, and HA restarts it on proxmox5 or proxmox3 with their UHD 630 if
# proxmox10 fails: disk and cloud-init drive on nas-shared, a CPU model
# every node has, and one PCI mapping with each node's iGPU. It replaces the
# helper-script LXC 100 on proxmox1. The plan, its install and the settings
# made by hand are in Justin's vault: 01. Projects/Jellyfin on NixOS.md and
# 02. Areas/Homelab/Hosts/jellyfin.md.
{ config, lib, inputs, sops-nix, ... }:
let
  facts = import ./facts.nix;

  sopsFile = ../../secrets/hosts/jellyfin.yaml;
  haveSecrets = builtins.pathExists sopsFile;

  fw = config.networking.firewall;
  interfaceRules = lib.filterAttrs
    (_: i: i.allowedTCPPorts != [ ] || i.allowedUDPPorts != [ ] || i.allowedTCPPortRanges != [ ] || i.allowedUDPPortRanges != [ ])
    fw.interfaces;
  # The NixOS firewall always trusts the loopback interface.
  trustedInterfaces = lib.subtractLists [ "lo" ] fw.trustedInterfaces;

  # Every new connection to this host: SSH and nginx, from the LAN and the
  # VPN. Jellyfin's own port (8096) and its discovery ports stay closed;
  # clients use the name.
  inboundRules = ''
    ip saddr { ${lib.concatStringsSep ", " facts.allowedSources} } tcp dport { 22, 80, 443 } accept comment "the LAN and the VPN"
  '';
in
{
  imports =
    lib.optional (builtins.pathExists ./hardware-configuration.nix) ./hardware-configuration.nix
    ++ [
      inputs.disko.nixosModules.disko
      ./disko.nix
      ./media.nix
      ./jellyfin.nix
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
    hostname = "jellyfin";
    stateVersion = "26.05";
    isServer = true;
  };

  # The Proxmox bootstrap template clones in as scsi0, which the guest sees
  # as /dev/sda.
  boot.loader.grub.devices = lib.mkForce [ "/dev/sda" ];

  # The MAC is fixed in Terraform; OPNsense keeps a DHCP reservation for it,
  # so the address survives HA recovery, and the NFS export can name it.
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
    # Until secrets/hosts/jellyfin.yaml exists the host still evaluates, with
    # a warning, and `nix run .#install` refuses to install it. The path goes
    # in as a string then, since Nix can't copy a missing file to the store.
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
    jellyfin: secrets/hosts/jellyfin.yaml doesn't exist yet, so this host
    can't be installed. Generate the host age key, add its recipient to
    .sops.yaml, create the file with sops and `git add` it
    (02. Areas/Homelab/Hosts/jellyfin.md in Justin's vault, "Secrets").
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
      message = "jellyfin: nothing is open to every source (got UDP ${toString fw.allowedUDPPorts} and port ranges); openings go in inboundRules.";
    }
    {
      assertion = interfaceRules == { } && trustedInterfaces == [ ];
      message = "jellyfin: no per-interface firewall openings or trusted interfaces (got ${toString (lib.attrNames interfaceRules ++ trustedInterfaces)}).";
    }
    {
      # Any other rule in extraInputRules is a new opening.
      assertion = fw.extraInputRules == inboundRules;
      message = "jellyfin: the firewall lets TCP 22, 80 and 443 in from ${toString facts.allowedSources}, nothing else.";
    }
    {
      assertion = !config.services.openssh.settings.PasswordAuthentication
        && !config.services.openssh.settings.KbdInteractiveAuthentication
        && config.services.openssh.settings.PermitRootLogin == "no";
      message = "jellyfin: SSH is key-only, without root.";
    }
  ];
}
