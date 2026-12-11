{ pkgs, lib, osConfig, ... }:

# GitKraken has an issue with honoring GUI scaling in linux
# so this file is a little more cumbersome to ensure we pass
# the required flag to the program to make sure it matches our
# desired UI scaling. Linux only: the desktop entry doesn't exist on
# darwin, and the Macs don't install GitKraken. There's no arm64 Linux
# build either, so the macbook goes without.

let
  gitkrakenScaled = pkgs.symlinkJoin {
    name = "gitkraken-scaled";
    paths = [ pkgs.gitkraken ];

    nativeBuildInputs = [ pkgs.makeWrapper ];

    postBuild = ''
      wrapProgram $out/bin/gitkraken \
        --add-flags "--force-device-scale-factor=1.25"
    '';
  };
in {
  config = lib.mkIf (osConfig.systemProfile.hasGui && !osConfig.systemProfile.isDarwin
    && lib.meta.availableOn pkgs.stdenv.hostPlatform pkgs.gitkraken) {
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
