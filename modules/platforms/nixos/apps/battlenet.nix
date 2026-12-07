# Battle.net, Blizzard's launcher, for World of Warcraft. Both are Windows
# apps, so they run under Proton through umu, which runs non-Steam games the
# way Steam runs its own. Proton is nixpkgs' Proton-GE, the one Steam has
# here too, so it moves with flake.lock. The Wine prefix, ~/Games/battlenet,
# holds Battle.net, WoW, and WoW's settings and addons; rebuilds and Proton
# updates leave it alone.
#
# The first `battlenet` downloads Blizzard's installer and runs it. After
# that it opens Battle.net, which installs and updates WoW. "World of
# Warcraft" in the app menu opens Battle.net and starts WoW.
#
# It also loads ntsync, the kernel's driver for Windows-style sync objects.
# Proton uses it whenever /dev/ntsync is there, which helps CPU-bound games
# like WoW in crowded places.
{ pkgs, lib, config, ... }:

let
  cfg = config.modules.apps.battlenet;

  battlenet = pkgs.writeShellApplication {
    name = "battlenet";
    runtimeInputs = [ pkgs.umu-launcher pkgs.curl pkgs.coreutils ];
    text = ''
      export WINEPREFIX="$HOME/Games/battlenet"
      export GAMEID=umu-battlenet
      export STORE=battlenet
      export PROTONPATH=${pkgs.proton-ge-bin.steamcompattool}

      launcher="$WINEPREFIX/drive_c/Program Files (x86)/Battle.net/Battle.net Launcher.exe"

      if [ ! -f "$launcher" ]; then
        # Not in /tmp: umu runs Proton in a sandbox with a /tmp of its own.
        setup="''${XDG_CACHE_HOME:-$HOME/.cache}/battlenet-setup"
        mkdir -p "$setup"
        trap 'rm -rf "$setup"' EXIT
        curl --fail --location --output "$setup/Battle.net-Setup.exe" \
          "https://downloader.battle.net/download/getInstallerForGame?os=win&gameProgram=BATTLENET_APP&version=Live"
        # The installer opens Battle.net when it's done. Opening it again
        # here would make Proton wait for that one to close first.
        umu-run "$setup/Battle.net-Setup.exe" --lang=enUS \
          --installpath="C:\Program Files (x86)\Battle.net"
        exit
      fi

      exec umu-run "$launcher" "$@"
    '';
  };

  desktopItems = [
    (pkgs.makeDesktopItem {
      name = "battlenet";
      desktopName = "Battle.net";
      exec = "battlenet";
      icon = "applications-games";
      categories = [ "Game" ];
    })
    (pkgs.makeDesktopItem {
      name = "world-of-warcraft";
      desktopName = "World of Warcraft";
      exec = ''battlenet "--exec=launch WoW"'';
      icon = "applications-games";
      categories = [ "Game" ];
    })
  ];
in {
  options.modules.apps.battlenet = {
    enable = lib.mkEnableOption "Battle.net under Proton, for World of Warcraft";
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ battlenet ] ++ desktopItems;
    boot.kernelModules = [ "ntsync" ];
  };
}
