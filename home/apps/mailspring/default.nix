# My mail client on the Linux machines. Canary has no Linux build.
{ lib, pkgs, ... }:
let
  # Electron only finds the keyring on desktops it knows, and Hyprland isn't one
  args = "--password-store=gnome-libsecret";

  # nixpkgs is still on 1.26.2. Drop package.nix once it has 2.0.2.
  mailspring =
    if lib.versionOlder pkgs.mailspring.version "2.0.2"
    then pkgs.callPackage ./package.nix {
      upstream = pkgs.path + "/pkgs/by-name/ma/mailspring";
      commandLineArgs = args;
    }
    else pkgs.mailspring.override { commandLineArgs = args; };
in
{
  home.packages = [ mailspring ];
}
