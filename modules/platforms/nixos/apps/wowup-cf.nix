# WowUp-CF, an addon manager for World of Warcraft: it installs and updates
# addons from CurseForge, Wago, WoWInterface and GitHub. It's the nixpkgs
# package, so it moves with flake.lock. CurseForge's own Linux app isn't in
# nixpkgs and is only offered as an unversioned "latest" download.
#
# A few CurseForge addons are missing from it: their authors only let
# CurseForge's own app hand them out.
#
# It finds WoW by itself only in Lutris's prefixes, not in Battle.net's
# (modules/platforms/nixos/apps/battlenet.nix). Add it once by hand under
# Options → Clients → Add New by picking Wow.exe in
# ~/Games/battlenet/drive_c/Program Files (x86)/World of Warcraft/_retail_.
# The addons and WowUp's settings stay in the home folder across rebuilds.
{ pkgs, lib, config, ... }:

let cfg = config.modules.apps.wowup-cf;
in {
  options.modules.apps.wowup-cf = {
    enable = lib.mkEnableOption "WowUp-CF, the World of Warcraft addon manager";
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ pkgs.wowup-cf ];
  };
}
