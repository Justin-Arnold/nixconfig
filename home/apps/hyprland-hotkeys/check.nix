# nix build .#checks.<system>.hyprland-hotkeys (and -laptop)
#
# data: a host's generated hypr/hyprland/data files, by name
{ pkgs, data }:
pkgs.runCommand "hyprland-hotkeys-tests"
  {
    # lua5_5 is the Lua that Hyprland embeds.
    nativeBuildInputs = [ pkgs.lua5_5 ];
  }
  ''
    mkdir -p config run
    cp -r ${../../dotfiles/hyprland} config/hyprland
    chmod u+w config/hyprland/data
    # home-manager generates these, they're not in the dotfiles
    ${pkgs.lib.concatStrings (pkgs.lib.mapAttrsToList (name: text: ''
      cp ${pkgs.writeText "hyprland-${name}.lua" text} config/hyprland/data/${name}.lua
    '') data)}
    export XDG_RUNTIME_DIR=$PWD/run

    run() {
      if ! lua ${./test.lua} "$PWD/config" >log 2>&1; then
        cat log
        exit 1
      fi
      cat log
      cat log >>$out
    }

    run
    # Again with Battery Saver on
    echo power-saver >run/power-mode
    POWER_MODE=power-saver run
  ''
