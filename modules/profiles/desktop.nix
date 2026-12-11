# Shared by every machine I actually sit at. Laptops add profiles/laptop.nix.
{ pkgs, lib, config, ...}:
let
  # No Discord build for arm64 Linux, so Vesktop on the macbook
  discord =
    if lib.meta.availableOn pkgs.stdenv.hostPlatform pkgs.discord
    then pkgs.discord
    else pkgs.vesktop;
in
{
  environment.systemPackages = with pkgs; [
    discord
    libsForQt5.qt5ct
    qt6Packages.qt6ct
    libsForQt5.qtstyleplugin-kvantum
    doublecmd
    grimblast
  ];

  qt = {
    enable = true;
    platformTheme = "gnome";
    style = "adwaita-dark";
  };

  ############################################################
  ## Boot
  ############################################################
  boot.loader.systemd-boot.enable = true;
  # The Asahi module forces this off, U-Boot has no EFI variables
  boot.loader.efi.canTouchEfiVariables = lib.mkDefault true;

  ############################################################
  ## Networking
  ############################################################
  networking.networkmanager.enable = true;

  ############################################################
  ## Login and sessions
  ############################################################
  # COSMIC's greeter, and COSMIC as a second session next to Hyprland
  services.displayManager.cosmic-greeter.enable = true;
  services.desktopManager.cosmic.enable = true;

  ############################################################
  ## Audio
  ############################################################
  services.pulseaudio.enable = false;
  security.rtkit.enable = true;
  services.pipewire = {
    enable = true;
    alsa.enable = true;
    # Only does anything on x86_64
    alsa.support32Bit = true;
    pulse.enable = true;
  };
}
