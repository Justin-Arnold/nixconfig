# Laptop stuff on top of profiles/desktop.nix. The macbook now, the Framework
# later. Anything specific to one machine stays in its host.
{ config, lib, pkgs, ... }:
let
  inherit (config.systemProfile) username;
in
{
  systemProfile.isLaptop = true;

  ############################################################
  ## Power
  ############################################################
  # Switched from Wayle's battery menu or Super + Shift + B. On the macbook
  # it only has Balanced and Power Saver.
  services.power-profiles-daemon.enable = true;

  services.upower = {
    enable = true;
    # Asahi can't hibernate
    criticalPowerAction = lib.mkDefault "PowerOff";
  };

  services.logind.settings.Login = {
    HandleLidSwitch = "suspend";
    HandleLidSwitchExternalPower = "suspend";
    # Keep running when it's closed at the desk with a monitor
    HandleLidSwitchDocked = "ignore";
    # On the MacBook it's right next to F12, too easy to hit
    HandlePowerKey = "ignore";
  };

  ############################################################
  ## Hardware
  ############################################################
  # COSMIC turns these on too, but the laptop shouldn't rely on it
  hardware.bluetooth.enable = true;
  services.libinput.enable = true;

  # brightnessctl's udev rule lets the video group change the backlights
  environment.systemPackages = [ pkgs.brightnessctl pkgs.playerctl ];
  services.udev.packages = [ pkgs.brightnessctl ];
  users.users.${username}.extraGroups = [ "video" ];

  ############################################################
  ## DNS
  ############################################################
  # Use whatever DNS the network hands out instead of 10.0.0.1, which only
  # works at home. Lab names away from home need the WireGuard VPN.
  networking.nameservers = [ ];

  ############################################################
  ## Lock screen
  ############################################################
  # Without this hyprlock can't check the password and never unlocks
  security.pam.services.hyprlock = { };

  ############################################################
  ## Home Manager
  ############################################################
  home-manager.users.${username}.imports = [
    ../../home/apps/hypridle.nix
    ../../home/apps/hyprlock.nix
    ../../home/apps/power-mode.nix
  ];
}
