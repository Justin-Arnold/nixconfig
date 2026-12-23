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
    grimblast
    playerctl
    # `waypipe ssh desktop <app>` runs a desktop app in a window here.
    # Needs to be on both ends.
    waypipe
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
  ## Desktop services
  ############################################################
  # Used to come from COSMIC. The login screen is desktopEnvironments/greeter.nix.

  # Claude, VS Code, Slack, Phyle, gh and doppler keep their secrets here.
  # 1Password is my SSH agent, so not this one.
  services.gnome.gnome-keyring.enable = true;
  services.gnome.gcr-ssh-agent.enable = false;
  # Electron apps only use the keyring on desktops they know, and Hyprland
  # isn't one, so they store secrets in plain text and warn about it. Claude's
  # launcher turns this into --password-store. VS Code's is in its own module.
  environment.sessionVariables.CLAUDE_PASSWORD_STORE = "gnome-libsecret";

  # Trash and USB drives in GTK file pickers
  services.gvfs.enable = true;

  # libinput's udev rules, for touchpads
  services.libinput.enable = true;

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
