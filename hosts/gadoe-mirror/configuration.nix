# gadoe-mirror: copies of CGLT's two instances on GaDOE's own servers (satchel-gaprd and
# cureum-inspireprd), for the PR previews on cglt-previews, which can't reach GaDOE. Those
# servers are only on GaDOE's Fortinet SSL-VPN, with password SSH. This VM holds the VPN login
# and the sparklsalt password, connects only while it pulls (pull.nix), and serves the copies
# read-only to cglt-previews (serve.nix). So neither the VPN nor GaDOE's passwords are ever on
# the host where PR code runs.
#
# Like the other lab VMs it can move between nodes (infra/terranix/hosts/gadoe-mirror.nix).
# There's no Docker: GaDOE's VPN pushes 172.17.0.0/16, Docker's default range. Its install,
# secrets and decisions are in Justin's vault, 01. Projects/GaDOE Preview Mirror.md (and, once
# written, 02. Areas/Homelab/Hosts/gadoe-mirror.md).
{ config, lib, inputs, sops-nix, ... }:
let
  facts = import ./facts.nix;
  macMiniKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA80MbGDPmyq9NruBH2oS0vVzFDXSH0oT+YqxrIW89Da hello@justin-arnold.com";

  sopsFile = ../../secrets/hosts/gadoe-mirror.yaml;
  haveSecrets = builtins.pathExists sopsFile;

  fw = config.networking.firewall;

  # Every new connection to this host: the Newt is dropped first (it's inside the LAN range and
  # carries Pangolin's traffic), then SSH is open to the LAN and the VPN, which include
  # cglt-previews, and nothing else is.
  inboundRules = ''
    ip saddr 10.0.0.72 counter drop comment "Pangolin's Newt"
    ip saddr { ${lib.concatStringsSep ", " facts.adminSources} } tcp dport 22 accept comment "the LAN and the VPN"
  '';
in
{
  imports =
    lib.optional (builtins.pathExists ./hardware-configuration.nix) ./hardware-configuration.nix
    ++ [
      inputs.disko.nixosModules.disko
      ./disko.nix
      ./pull.nix
      ./serve.nix
      ../../modules/common
      ../../modules/profiles/server.nix
      ../../modules/platforms/nixos

      sops-nix.nixosModules.sops
    ];

  options.gadoeMirror.nightly = lib.mkOption {
    type = lib.types.bool;
    default = false;
    description = "Run the pull every night at 01:30 New York time (pull.nix).";
  };

  config = {
    systemProfile = {
      hostname = "gadoe-mirror";
      stateVersion = "26.05";
      isServer = true;
    };

    # Off until the first pulls have been watched and the previews work.
    gadoeMirror.nightly = false;

    # By id: with two disks the guest may name either one sda (disko.nix).
    boot.loader.grub.devices = lib.mkForce [ config.disko.devices.disk.main.device ];

    # The MAC is fixed in Terraform; OPNsense keeps a DHCP reservation for it (facts.nix), so
    # the address survives migration and HA recovery.
    networking.useDHCP = lib.mkDefault true;

    profiles.server = {
      authorizedKeys = [ macMiniKey ];
      # Upgrades are deliberate (nix run .#switch): a nightly upgrade that reboots would cut a
      # pull of several hours short.
      autoUpgrade.enable = false;
    };

    ############################################################
    ## Network
    ############################################################
    networking.nftables.enable = true;
    networking.firewall.allowedTCPPorts = lib.mkForce [ ];
    networking.firewall.extraInputRules = inboundRules;

    services.openssh.settings.AllowUsers = [ config.systemProfile.username facts.readUser ];

    ############################################################
    ## Secrets (SOPS, host-scoped key)
    ############################################################
    sops = {
      defaultSopsFile = if haveSecrets then sopsFile else toString sopsFile;
      validateSopsFiles = haveSecrets;
      # Dedicated host identity, installed by `nix run .#install` with HOST_AGE_KEY_FILE. The
      # operator key is never copied to this host.
      age.keyFile = "/var/lib/sops-nix/key.txt";
      age.sshKeyPaths = [ ];
      gnupg.sshKeyPaths = [ ];
    };

    ############################################################
    ## Guards
    ############################################################
    assertions = [
      {
        assertion = config.networking.nftables.enable && fw.allowedUDPPorts == [ ]
          && fw.allowedTCPPortRanges == [ ] && fw.allowedUDPPortRanges == [ ]
          && fw.extraInputRules == inboundRules;
        message = "gadoe-mirror: only SSH, from the LAN and the VPN, is open; openings go in inboundRules.";
      }
      {
        assertion = !config.services.openssh.settings.PasswordAuthentication
          && !config.services.openssh.settings.KbdInteractiveAuthentication
          && config.services.openssh.settings.PermitRootLogin == "no";
        message = "gadoe-mirror: SSH is key-only, without root.";
      }
      {
        assertion = !(config.virtualisation.docker.enable or false);
        message = "gadoe-mirror: no Docker; GaDOE's VPN pushes 172.17.0.0/16, Docker's default range.";
      }
    ];
  };
}
