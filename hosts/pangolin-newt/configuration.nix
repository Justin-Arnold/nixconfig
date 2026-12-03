{ config, pkgs, sops-nix, ... }:

{
  imports =
    [ 
      ./hardware-configuration.nix
      ../../modules/common
      ../../modules/profiles/server.nix
      ../../modules/platforms/nixos

      sops-nix.nixosModules.sops
    ];

  environment.systemPackages = with pkgs; [
    fosrl-newt
  ];

  systemProfile = {
    hostname = "pangolin-newt";
    stateVersion = "25.05";
    isServer = true;
  };

  # Upgrades are deliberate: nixos-rebuild from the desktop. The profile's
  # nightly upgrade has no flake to upgrade from, so it failed every night.
  profiles.server.autoUpgrade.enable = false;

  sops = {
    defaultSopsFile = ../../secrets/hosts/pangolin-newt.yaml;
    # Dedicated host identity. This VM isn't in infra/terranix, so nothing
    # installs the key: it was put at this path by hand (Justin's vault,
    # 02. Areas/Homelab/Hosts/pangolin-newt.md, "Secrets"). The operator key
    # is never copied to this host.
    age.keyFile = "/var/lib/sops-nix/key.txt";
    age.sshKeyPaths = [ ];
    gnupg.sshKeyPaths = [ ];

    secrets."pangolin/newt/id" = {};
    secrets."pangolin/newt/secret-key" = {};
  };

  sops.templates."fosrl-newt.env" = {
    content = ''
      NEWT_ID=${config.sops.placeholder."pangolin/newt/id"}
      NEWT_SECRET=${config.sops.placeholder."pangolin/newt/secret-key"}
    '';
    mode = "0440";
    owner = "root";
    group = "keys";
  };

  systemd.services.fosrl-newt = {
    description = "FOSRL Newt Service";
    wantedBy = [ "multi-user.target" ];
    after = [ "network.target" ];

    serviceConfig = {
     ExecStart = pkgs.writeShellScript "fosrl-newt-start" ''
        source ${config.sops.templates."fosrl-newt.env".path}
        
        exec ${pkgs.fosrl-newt}/bin/newt \
          --id "$NEWT_ID" \
          --secret "$NEWT_SECRET" \
          --endpoint https://tunnel.servicestack.xyz
      '';

      Restart = "always";
      RestartSec = "10s";
      
      DynamicUser = true;
      SupplementaryGroups = [ config.users.groups.keys.name ];
    };
  };
}