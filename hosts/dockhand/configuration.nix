{ config, lib, inputs, sops-nix, ... }:
{
  imports =
    lib.optional (builtins.pathExists ./hardware-configuration.nix) ./hardware-configuration.nix
    ++ [
      inputs.disko.nixosModules.disko
      ./disko.nix
      ../../modules/common
      ../../modules/profiles/server.nix
      ../../modules/platforms/nixos
      ../../modules/roles/docker.nix
      ../../modules/roles/beszel-agent.nix

      sops-nix.nixosModules.sops
    ];

  systemProfile = {
    hostname = "dockhand";
    stateVersion = "25.05";
    isServer = true;
  };

  # Upgrades are deliberate: nix flake update + nix run .#switch. The
  # profile's nightly upgrade has no flake to upgrade from, so it failed
  # every night from June to December 2026.
  profiles.server.autoUpgrade.enable = false;

  boot.loader.grub.devices = lib.mkForce [ "/dev/sda" ];

  roles.docker = {
    enable = true;
    dockhandManaged.enable = false;
  };

  networking.useDHCP = lib.mkDefault true;

  # Reports to the Beszel hub on dashboard (off until the hub key exists).
  roles.beszelAgent = {
    enable = true;
    tokenSecret = "beszel/agent-token";
  };

  sops = {
    defaultSopsFile = ../../secrets/hosts/dockhand.yaml;
    # Dedicated host identity, installed by `nix run .#install` with
    # HOST_AGE_KEY_FILE. The operator key is never copied to this host.
    age.keyFile = "/var/lib/sops-nix/key.txt";
    age.sshKeyPaths = [ ];
    gnupg.sshKeyPaths = [ ];

    secrets."dockhand/env" = {
      owner = "root";
      group = "root";
      mode = "0400";
    };
  };

  systemd.tmpfiles.rules = [
    "d /opt/dockhand 0750 root root -"
  ];

  virtualisation.oci-containers.containers.dockhand = {
    image = "fnsys/dockhand:latest";
    autoStart = true;
    ports = [ "3000:3000" ];
    volumes = [
      "/var/run/docker.sock:/var/run/docker.sock"
      "/opt/dockhand:/opt/dockhand"
    ];
    environment = {
      DATA_DIR = "/opt/dockhand";
      HOST_DATA_DIR = "/opt/dockhand";
      NODE_ENV = "production";
    };
    environmentFiles = [
      config.sops.secrets."dockhand/env".path
    ];
  };

  networking.firewall.allowedTCPPorts = [ 3000 ];
}
