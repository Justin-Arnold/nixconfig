{ config, lib, pkgs, ... }:

{
  # Remove this override once nixpkgs catches up. The old indexer rewrites
  # unchanged files on every rescan (vicinaehq/vicinae#2207).
  programs.vicinae.package = lib.mkIf (lib.versionOlder pkgs.vicinae.version "0.31.2")
    (pkgs.vicinae.overrideAttrs (final: _: {
      version = "0.31.2";
      src = pkgs.fetchFromGitHub {
        owner = "vicinaehq";
        repo = "vicinae";
        tag = "v${final.version}";
        hash = "sha256-UXRHfW7u8B0guKSHSnLh1k+veXP5jfmI0mKd8jGmSsg=";
      };
      apiDeps = pkgs.fetchNpmDeps {
        src = "${final.src}/src/typescript/api";
        hash = "sha256-G6r9YyAINw+KUSGa5IpWLr5MKGn7aeGjHmwt8aZtKUE=";
      };
      extensionManagerDeps = pkgs.fetchNpmDeps {
        src = "${final.src}/src/typescript/extension-manager";
        hash = "sha256-lQw8Cvlbm3lZjY/VGMGu/pZ9IVn4c+CJ+IPeXSAHMK8=";
      };
    }));

  # search_files_in_root only controls the launcher UI. Keep the background
  # indexer out of browser profiles, build trees and other high-churn paths.
  programs.vicinae.settings.providers.files.preferences.indexingPaths =
    map (dir: "${config.home.homeDirectory}/${dir}") [
      "Desktop"
      "Documents"
      "Downloads"
      "Music"
      "Pictures"
      "Videos"
    ];
}
