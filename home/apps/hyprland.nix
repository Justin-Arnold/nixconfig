{ config, inputs, lib, osConfig, pkgs, ... }:
let
  gneiss = inputs.gneiss.packages.${pkgs.stdenv.hostPlatform.system};

  # Each theme's name in Vicinae's theme list. Vicinae ships the first two;
  # Gneiss's is installed below.
  vicinaeTheme = {
    zenwritten-dark = "zenwritten-dark";
    nord = "nord";
    gneiss = "gneiss";
  }.${osConfig.systemProfile.theme};

  # Monitors and workspace groups from systemProfile, for the Lua config
  inherit (osConfig.systemProfile) displays workspaceGroups;
  outputOf = name: (lib.findFirst (d: d.name == name) null displays).output;
  displaysLua = {
    monitors = map (d: {
      inherit (d) name output mode position scale;
      power_saver_mode = d.powerSaverMode;
    }) displays;
    groups = map (g: {
      inherit (g) name workspaces;
      monitor = if g.display == null then null else outputOf g.display;
    }) workspaceGroups;
  };

  # Every Hyprland bind with a description, searchable by what it does.
  # Bound to Super + / (config/hotkeys.lua) and listed in the launcher as
  # "Hotkeys". hyprctl comes from the session, to match the running Hyprland.
  hotkeys = pkgs.writeShellApplication {
    name = "hypr-hotkeys";
    runtimeInputs = [ pkgs.jq config.programs.vicinae.package ];
    text = ''
      rows="$(hyprctl binds -j | jq -r '
        def mods: .modmask as $m
          | [[64, "Super"], [4, "Ctrl"], [1, "Shift"], [8, "Alt"]]
          | map(select(($m / .[0] | floor) % 2 == 1) | .[1]);
        def key: {"slash": "/", "grave": "`", "Return": "Enter", "Escape": "Esc"}[.key] // .key;
        .[]
        | select(.has_description)
        # hyprshell adds release binds on the modifiers to close its switcher.
        | select(.description | startswith("hyprshell-keybind: Close") | not)
        | (.description
            | sub("^hyprshell-keybind: "; "") | sub(" with .*$"; "") | sub("Switch"; "window switcher")
          ) as $what
        | "\($what)  —  \(mods + [key] | join(" + "))"
      ' | sort -u)"

      printf '%s\n' "$rows" | vicinae dmenu \
        --navigation-title Hotkeys \
        --placeholder "Search hotkeys by what they do" \
        --section-title "{count} hotkeys" \
        --no-quick-look >/dev/null || true
    '';
  };

  # Movie Mode turns every monitor but the main one off, or back on. DPMS
  # off keeps them plugged in as far as Hyprland knows, so their workspaces
  # stay put. A dpms dispatch for a monitor Hyprland can't find turns off
  # every monitor, the main one too, so this only sends names it just
  # listed.
  sideOutputs = map (d: d.output) (lib.drop 1 displays);
  movieMode = pkgs.writeShellApplication {
    name = "movie-mode";
    runtimeInputs = [ pkgs.jq ];
    text = ''
      # "<connector> <on?>" for each side monitor that's plugged in.
      # desc: matches the start of the description, the way Hyprland does.
      sides="$(hyprctl monitors -j | jq -r --argjson outputs ${lib.escapeShellArg (builtins.toJSON sideOutputs)} '
        .[] as $m
        | select($outputs | any(. as $o
            | if $o | startswith("desc:")
              then $m.description | startswith($o | ltrimstr("desc:") | trim)
              else $o == $m.name end))
        | "\($m.name) \($m.dpmsStatus)"')"

      if [ -z "$sides" ]; then
        echo "movie-mode: no side monitors plugged in" >&2
        exit 1
      fi

      # Any of them still on, they all go off. Otherwise they all come back.
      if [[ "$sides" == *" true"* ]]; then action=off; else action=on; fi

      while read -r name _; do
        hyprctl dispatch "hl.dsp.dpms({ action = '$action', monitor = '$name' })" >/dev/null
      done <<<"$sides"
    '';
  };
in
{
  xdg.desktopEntries.hypr-hotkeys = {
    name = "Hotkeys";
    genericName = "Keyboard shortcuts";
    comment = "Search Hyprland hotkeys by what they do";
    exec = "${hotkeys}/bin/hypr-hotkeys";
    icon = "input-keyboard";
    terminal = false;
    categories = [ "Utility" ];
    settings.Keywords = "keybinds;shortcuts;keys;hyprland;";
  };

  xdg.desktopEntries.movie-mode = lib.mkIf (sideOutputs != [ ]) {
    name = "Movie Mode";
    genericName = "Side monitors off";
    comment = "Turn every monitor but the main one off, or back on";
    exec = "${movieMode}/bin/movie-mode";
    icon = "video-display";
    terminal = false;
    categories = [ "Utility" ];
    settings.Keywords = "movie;film;video;monitors;screens;dark;dpms;";
  };

  home.packages = lib.optional (sideOutputs != [ ]) movieMode ++ [
    hotkeys
    (pkgs.writeShellApplication {
      name = "hypr-popout";
      runtimeInputs = [
        pkgs.alacritty
        pkgs.gnugrep
        pkgs.gnused
        pkgs.hyprland
      ];
      text = ''
        set -euo pipefail

        popout_name="''${2:-}"
        popout_class=""
        popout_workspace=""
        popout_command=""

        resolve_popout() {
          case "$1" in
            aichat)
              popout_class="aichat-popup"
              popout_workspace="aichat-popout"
              popout_command="alacritty --class aichat-popup -e aichat"
              ;;
            codex)
              popout_class="codex-popup"
              popout_workspace="codex-popout"
              popout_command="alacritty --class codex-popup -e codex"
              ;;
            terminal)
              popout_class="terminal-popup"
              popout_workspace="terminal-popout"
              popout_command="alacritty --class terminal-popup"
              ;;
            *)
              echo "unknown popout: $1" >&2
              exit 64
              ;;
          esac
        }

        client_exists() {
          hyprctl clients | grep -Fq "class: $popout_class"
        }

        active_workspace() {
          hyprctl activeworkspace -j | sed -n 's/.*"name":"\([^"]*\)".*/\1/p'
        }

        start_popout() {
          if ! client_exists; then
            hyprctl dispatch exec "[workspace special:$popout_workspace silent] $popout_command" >/dev/null
          fi
        }

        toggle_popout() {
          if client_exists; then
            hyprctl dispatch togglespecialworkspace "$popout_workspace" >/dev/null
            return
          fi

          start_popout
          if [ "$(active_workspace)" != "special:$popout_workspace" ]; then
            hyprctl dispatch togglespecialworkspace "$popout_workspace" >/dev/null
          fi
        }

        close_active() {
          active_class="$(hyprctl activewindow | sed -n 's/^[[:space:]]*class: //p')"
          case "$active_class" in
            aichat-popup)
              hyprctl dispatch togglespecialworkspace aichat-popout >/dev/null
              ;;
            codex-popup)
              hyprctl dispatch togglespecialworkspace codex-popout >/dev/null
              ;;
            terminal-popup)
              hyprctl dispatch togglespecialworkspace terminal-popout >/dev/null
              ;;
            *)
              hyprctl dispatch killactive >/dev/null
              ;;
          esac
        }

        start_all() {
          for name in aichat codex terminal; do
            resolve_popout "$name"
            start_popout
          done
        }

        case "''${1:-}" in
          start)
            if [ "$popout_name" = "all" ]; then
              start_all
            else
              resolve_popout "$popout_name"
              start_popout
            fi
            ;;
          toggle)
            resolve_popout "$popout_name"
            toggle_popout
            ;;
          close-active)
            close_active
            ;;
          *)
            echo "usage: hypr-popout {start <name|all>|toggle <name>|close-active}" >&2
            exit 64
            ;;
        esac
      '';
    })
  ];

  programs.vicinae = {
    enable = true;
    systemd.enable = true;
    mutableSettings = true;
    enableFirefoxIntegration = false;
    settings = {
      close_on_focus_loss = true;
      pop_to_root_on_close = true;
      search_files_in_root = false;
      # Hyprland handles Meta+Space through vicinae toggle.
      global_shortcuts.toggle = "";
      launcher_window.layer_shell.enabled = true;
      # These override a theme picked in Vicinae's settings, which it saves
      # to its own settings.json.
      theme = {
        dark.name = vicinaeTheme;
        light.name = vicinaeTheme;
      };
    };
  };

  # Gneiss's Vicinae theme, from the gneiss flake input. Vicinae reads
  # themes from its data folder, not its config folder: a theme name it
  # can't find falls back to its own default. It restarts when the theme
  # changes, as it does for programs.vicinae.themes.
  #
  # It also restarts when the system's or the user's packages change: it
  # keeps the app list it read at start, and a rebuild swaps those profiles
  # whole, which it doesn't notice, so newly installed apps were missing.
  xdg.dataFile."vicinae/themes/gneiss.toml".source = gneiss.vicinae;
  systemd.user.services.vicinae.Unit.X-Restart-Triggers = [
    "${gneiss.vicinae}"
    "${osConfig.system.path}"
    "${config.home.path}"
  ];

  wayland.windowManager.hyprland = {
    enable = true;

    package = null;
    portalPackage = null;
    configType = "lua";
    systemd.enable = false;

    extraConfig = ''
      hl.plugin.load("${pkgs.hyprlandPlugins.hy3}/lib/libhy3.so")


      local config_home =
        os.getenv("XDG_CONFIG_HOME")
        or (os.getenv("HOME") .. "/.config")

      package.path =
        config_home .. "/hypr/?.lua;"
        .. config_home .. "/hypr/?/init.lua;"
        .. package.path

      require("hyprland.init")
    '';
  };

  xdg.configFile = {
    "hypr/hyprland" = {
      source = ../dotfiles/hyprland;
      recursive = true;
    };

    # The theme's palette for the Lua config, by role. Hex without the "#",
    # the way Hyprland's rgba() takes it.
    "hypr/hyprland/data/colors.lua".text = ''
      -- Generated from systemProfile.palette by home/apps/hyprland.nix.
      return ${lib.generators.toLua { }
        (lib.mapAttrs (_: hex: lib.toLower (lib.removePrefix "#" hex)) osConfig.systemProfile.palette)}
    '';

    # No store paths in these, the checks read them for every host
    "hypr/hyprland/data/displays.lua".text = ''
      -- Generated by home/apps/hyprland.nix
      return ${lib.generators.toLua { } displaysLua}
    '';
    "hypr/hyprland/data/host.lua".text = ''
      -- Generated by home/apps/hyprland.nix
      return ${lib.generators.toLua { } { laptop = osConfig.systemProfile.isLaptop; }}
    '';
  };
}
