# 2021 16" MacBook Pro (M1 Max) running Asahi. macOS is still installed for
# firmware updates. Install and rollback steps are in the vault's macbook note.
{ config, pkgs, ... }:
let
  # The notch rows are blacked out unless the notch option is on
  panel = if config.macbook.experimental.notch then "3456x2234" else "3456x2160";
in
{
  imports = [
    ./hardware-configuration.nix
    ./asahi.nix
    ./cpu-power.nix
    ./suspend-battery.nix
    ./experimental.nix
    ../../modules/common
    ../../modules/platforms/nixos
    ../../modules/profiles/desktop.nix
    ../../modules/profiles/laptop.nix
  ];

  ############################################################
  ## System Profile
  ############################################################
  systemProfile = {
    hostname = "macbook";
    stateVersion = "26.11";
    hasGui = true;
    forCglt = true;

    # 120 Hz at 2x, 60 Hz in Battery Saver
    displays = [
      {
        name = "built-in";
        output = "eDP-1";
        mode = "highrr";
        powerSaverMode = "${panel}@60";
        scale = "2";
        wallpaper = "center";
      }
    ];
    # Default workspace groups, they just follow focus
  };

  # The 476 MiB EFI partition also holds Asahi firmware and m1n1.
  # Leave room for three distinct kernel and initrd pairs.
  boot.loader.systemd-boot.configurationLimit = 3;

  ############################################################
  ## Keyboard
  ############################################################
  # Ctrl in the corner like a normal keyboard. Cmd is already Super.
  boot.kernelParams = [ "hid_apple.swap_fn_leftctrl=1" ];

  ############################################################
  ## Apps
  ############################################################
  # NetworkManager owns the on-demand VPN profile and its key. Use wg
  # to check the last handshake and transfer counters.
  environment.systemPackages = [ pkgs.wireguard-tools ];

  # My file manager. Its flake builds for arm too.
  modules.apps.phyle.enable = true;

  ##############################################################
  ## Home Manager Configuration
  ##############################################################
  home-manager.users.${config.systemProfile.username} = { ... }: {
    # Needs the operator age key copied to ~/.config/sops/age/keys.txt
    imports = [ ../../home/roles/provisioning-runner.nix ];
  };
}
