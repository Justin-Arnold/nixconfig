# Minion, ESOUI's addon manager for The Elder Scrolls Online: it installs and
# updates addons from esoui.com. It's the nixpkgs package (unfree, a Java app),
# so it moves with flake.lock.
#
# ESO runs through Steam under Proton, so its addons live in the game's Proton
# prefix, not in ~/Documents. Give Minion that folder by hand the first time:
# ~/.local/share/Steam/steamapps/compatdata/306130/pfx/drive_c/users/steamuser/Documents/Elder Scrolls Online/live/AddOns
# The addons and Minion's settings stay in the home folder across rebuilds.
{ pkgs, lib, config, ... }:

let
  cfg = config.modules.apps.minion;

  # nixpkgs' package has two packaging bugs, fixed here until it's fixed
  # upstream:
  # - It declares its desktop entry but lacks the hook that installs it, so
  #   app launchers can't find Minion.
  # - It builds its launcher during install, before the GTK hook has worked
  #   out where GTK's settings schemas are, so the launcher doesn't point at
  #   them. Minion then aborts as soon as it opens a folder picker. Wrapping
  #   it again after that hook, with GTK as an input, adds them.
  minion = pkgs.minion.overrideAttrs (old: {
    nativeBuildInputs = old.nativeBuildInputs ++ [ pkgs.copyDesktopItems ];
    buildInputs = (old.buildInputs or [ ]) ++ [ pkgs.gtk3 pkgs.gsettings-desktop-schemas ];
    postFixup = (old.postFixup or "") + ''
      wrapProgram $out/bin/minion "''${gappsWrapperArgs[@]}"
    '';
  });
in {
  options.modules.apps.minion = {
    enable = lib.mkEnableOption "Minion, the Elder Scrolls Online addon manager";
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ minion ];
  };
}
