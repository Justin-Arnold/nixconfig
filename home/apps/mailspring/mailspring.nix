# Mailspring 2.0.2. nixpkgs is still on 1.26.2; drop package.nix once it has
# 2.0.2. Shared by default.nix and the theme's check.
{ lib, pkgs, commandLineArgs ? "" }:
if lib.versionOlder pkgs.mailspring.version "2.0.2"
then pkgs.callPackage ./package.nix {
  upstream = pkgs.path + "/pkgs/by-name/ma/mailspring";
  inherit commandLineArgs;
}
else pkgs.mailspring.override { inherit commandLineArgs; }
