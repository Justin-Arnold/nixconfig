{ pkgs, lib, osConfig, ... }:

# GitKraken has an issue with honoring GUI scaling in linux
# so this file is a little more cumbersome to ensure we pass
# the required flag to the program to make sure it matches our
# desired UI scaling. Linux only: the desktop entry doesn't exist on
# darwin, and the Macs don't install GitKraken.

let
  # GitKraken has shipped an arm64 Linux build since 11.8, still called a
  # preview, but nixpkgs only packages x64. On arm Linux, point the nixpkgs
  # package at the arm64 tarball. Its version is pinned here, so bump it
  # and the hash together.
  gitkraken =
    if pkgs.stdenv.hostPlatform.isLinux && pkgs.stdenv.hostPlatform.isAarch64
    then pkgs.gitkraken.overrideAttrs (old: rec {
      version = "12.6.1";
      src = pkgs.fetchzip {
        url = "https://api.gitkraken.dev/releases/production/linux/arm64/${version}/gitkraken-aarch64.tar.gz";
        hash = "sha256-RQaksfx2umaso50Q59pap5gmY6C2qODEGoU8QeVipL0=";
      };
      # nixpkgs swaps in the static-SSL nodegit by its x64 file name
      postFixup = builtins.replaceStrings
        [ "x64-ubuntu-20" ] [ "arm64-ubuntu-20" ] old.postFixup;
      meta = old.meta // { platforms = [ "aarch64-linux" ]; };
    })
    else pkgs.gitkraken;

  gitkrakenScaled = pkgs.symlinkJoin {
    name = "gitkraken-scaled";
    paths = [ gitkraken ];

    nativeBuildInputs = [ pkgs.makeWrapper ];

    postBuild = ''
      wrapProgram $out/bin/gitkraken \
        --add-flags "--force-device-scale-factor=1.25"
    '';
  };
in {
  config = lib.mkIf (osConfig.systemProfile.hasGui && !osConfig.systemProfile.isDarwin
    && lib.meta.availableOn pkgs.stdenv.hostPlatform gitkraken) {
    home.packages = [
      gitkrakenScaled
    ];

    # This makes sure the app launchers using the wrapped binary
    xdg.desktopEntries.gitkraken = {
      name = "GitKraken";
      genericName = "Git Client";
      exec = "gitkraken %U";
      icon = "gitkraken";
      terminal = false;
      categories = [ "Development" ];
    };
  };
}
