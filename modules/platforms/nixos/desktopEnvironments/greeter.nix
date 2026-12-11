# Login screen. ReGreet runs in its own small Hyprland so it gets my
# monitors, scale and theme instead of cage's defaults.
{ config, lib, pkgs, ... }:
let
  enabled = config.modules.roles.nixos.desktopEnvironments.hyprland.enable;
  inherit (config.systemProfile) displays palette;
  hyprland = config.programs.hyprland.package;
  regreet = config.services.displayManager.regreet.package;
  toLua = lib.generators.toLua { };

  # ReGreet shows up on the first screen GTK finds, so only the main
  # display is on. The rest stay dark.
  main = if displays == [ ] then null else lib.head displays;
  others = lib.drop 1 displays;

  wallpaper =
    if main != null && main.wallpaper != null
    then ../../../../home/wallpapers/gneiss-foliation-${
      if main.wallpaper == "center" then "3440x1440" else "2560x2880-${main.wallpaper}"
    }.png
    else null;

  greeterConfig = ''
    ${lib.optionalString (main != null) "hl.monitor(${toLua {
      inherit (main) output mode scale;
      position = "0x0";
    }})"}
    ${lib.concatMapStrings (d: "hl.monitor(${toLua { inherit (d) output; disabled = true; }})\n") others}
    hl.monitor(${toLua { output = ""; mode = "preferred"; position = "auto"; scale = "auto"; }})

    hl.config(${toLua {
      misc = {
        disable_hyprland_logo = true;
        disable_splash_rendering = true;
        disable_hyprland_guiutils_check = true;
        background_color = "rgb(${lib.removePrefix "#" palette.bg})";
      };
      ecosystem = {
        no_update_news = true;
        no_donation_nag = true;
      };
      animations.enabled = false;
      input.touchpad = {
        natural_scroll = true;
        tap_to_click = true;
      };
    }})

    -- Hyprland quits once ReGreet hands off to my session. No portals,
    -- they make ReGreet hang for a while on start.
    hl.on("hyprland.start", function()
      hl.exec_cmd(${toLua "env GTK_USE_PORTAL=0 GDK_DEBUG=no-portals ${lib.getExe regreet}; ${lib.getExe' hyprland "hyprctl"} dispatch 'hl.dsp.exit()'"})
    end)
  '';

  c = role: palette.${role};
  css = ''
    window {
      background-color: ${c "bg"};
      color: ${c "fg"};
    }

    frame.background {
      background-color: ${c "surface"};
      border: 1px solid ${c "border"};
      border-radius: 10px;
      padding: 12px;
    }

    entry, button, combobox button {
      background-color: ${c "elevated"};
      background-image: none;
      color: ${c "fg"};
      border-color: ${c "border"};
      box-shadow: none;
    }

    button.suggested-action {
      background-color: ${c "accent"};
      color: ${c "on-accent"};
    }

    button.destructive-action {
      color: ${c "red"};
    }

    button.destructive-action:hover {
      background-color: ${c "red"};
      color: ${c "bg"};
    }
  '';
in
{
  config = lib.mkIf enabled {
    services.displayManager.regreet = {
      enable = true;
      font = {
        inherit (config.systemProfile.fonts.primary) package;
        name = config.systemProfile.fonts.primary.family;
      };
      settings = {
        GTK.application_prefer_dark_theme = true;
      } // lib.optionalAttrs (wallpaper != null) {
        background = {
          path = "${wallpaper}";
          fit = "Cover";
        };
      };
      extraCss = css;
    };

    environment.etc."greetd/hyprland.lua".text = greeterConfig;

    services.greetd.settings.default_session.command =
      "${pkgs.dbus}/bin/dbus-run-session ${lib.getExe' hyprland "start-hyprland"} -- -c /etc/greetd/hyprland.lua";

    # Hyprland wants a home to write its cache to
    users.users.greeter = {
      home = "/var/lib/greeter";
      createHome = true;
    };
  };
}
