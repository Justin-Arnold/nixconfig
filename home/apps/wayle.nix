# https://wayle.app/guide/getting-started-nixos

{ config, inputs, lib, osConfig, pkgs, ... }:
let
  fontFamily = osConfig.systemProfile.fonts.primary.family;
  inherit (osConfig.systemProfile) theme palette;
  wayle = lib.getExe' config.services.wayle.package "wayle";
  tomlFormat = pkgs.formats.toml { };

  # Wayle's ten color roles. Wayle has no setting that names a theme, so the
  # colors themselves go in the config. Gneiss has a Wayle theme of its own,
  # in the gneiss input; the other themes map their palette's roles here.
  waylePalette =
    if theme == "gneiss" then inputs.gneiss.lib.wayle.palette
    else {
      inherit (palette) bg surface elevated fg fg-muted red yellow green blue;
      primary = palette.accent;
    };

  homeVpn = osConfig.systemProfile.hostname == "macbook";
  # The VPN toggle belongs beside the network controls.
  left = [ "dashboard" "hyprland-workspaces" ]
    ++ map (module: "custom-${module.id}") (lib.filter (module: module.id != "home-vpn")
      (config.services.wayle.settings.modules.custom or [ ]));
  # One network menu follows the active connection (including a docked laptop).
  right = [
    "systray"
    { name = "status"; modules = [ "bluetooth" "network" "volume" ]; }
  ] ++ lib.optional homeVpn "custom-home-vpn"
    ++ lib.optional osConfig.systemProfile.isLaptop "battery"
    ++ [ "clock" "notifications" ];

  # Roles follow the selected theme. The dashboard uses the same accent for
  # active switches. Keep the volume level and mute glyphs, without a number.
  neutral = {
    icon-color = "fg-default";
    label-color = "fg-default";
    button-bg-color = "bg-surface";
  };
  compact = neutral // { label-show = false; };

  # Settings declared here that Wayle's settings panel or CLI can override
  # in runtime.toml. Wayle resets individual settings, including whole lists.
  overridable = lib.collect builtins.isString (lib.mapAttrsRecursive
    (path: _: lib.concatStringsSep "." path) config.services.wayle.settings);
in
{
  imports = [
    {
      options.wayle.notchedOutput = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        example = "eDP-1";
        description = "Connector of a display with a camera notch in the bar's row. Its bar leaves the center empty.";
      };
    }
  ];

  # Wayle gives runtime settings priority over the Home Manager config, so a
  # config change clears the overrides of what's declared here. A theme
  # picked in Wayle's settings lasts until then; `wayle config reset` with
  # one of these paths clears it sooner.
  xdg.configFile."wayle/config.toml".onChange = ''
    if [[ -f ${lib.escapeShellArg "${config.xdg.configHome}/wayle/runtime.toml"} ]]; then
      for path in ${lib.escapeShellArgs overridable}; do
        XDG_CONFIG_HOME=${lib.escapeShellArg config.xdg.configHome} ${wayle} config reset "$path" >/dev/null
      done
    fi
  '';

  # The same colors as a Wayle theme file, so the theme is also listed in
  # Wayle's settings: Gneiss's own file, or one made here. Wayle has Nord
  # built in, and skips a file named after a built-in.
  xdg.configFile."wayle/themes/${theme}.toml" = lib.mkIf (theme != "nord") {
    source =
      if theme == "gneiss" then inputs.gneiss.packages.${pkgs.stdenv.hostPlatform.system}.wayle
      else tomlFormat.generate "wayle-theme-${theme}.toml"
        # Theme files spell this one with an underscore; the config, with a
        # hyphen.
        (lib.removeAttrs waylePalette [ "fg-muted" ] // { fg_muted = waylePalette.fg-muted; });
  };

  # Reload the font map when the installed primary font changes.
  systemd.user.services.wayle.Unit.X-Restart-Triggers = [
    osConfig.systemProfile.fonts.primary.package
  ];

  services.wayle = {
    enable = true;

    package = pkgs.wayle.overrideAttrs (oldAttrs: {
      # Wayle's SQLite-backed modules link libsqlite3, which is missing from
      # the nixpkgs 0.7.1 package inputs.
      buildInputs = (oldAttrs.buildInputs or [ ]) ++ [ pkgs.sqlite ];
    });

    # Whether to automatically install soft dependencies used by wayle that
    # will be required based on your config.
    autoInstallDependencies = true;

    settings = {
      general = {
        font-sans = fontFamily;
        font-mono = fontFamily;
      };

      styling = {
        # Static colors. The other providers (matugen, pywal, wallust) take
        # them from the wallpaper instead, and can recolor the terminals too.
        theme-provider = "wayle";
        palette = waylePalette;
      };

      bar = {
        background-opacity = 0;
        button-variant = "basic";
        button-group-background = "bg-surface";
        button-group-module-gap = 0;
        # Wayle uses the layout for a monitor's connector if there is one, else "*"
        layout =
          lib.optional (config.wayle.notchedOutput != null) {
            monitor = config.wayle.notchedOutput;
            inherit left right;
            center = [ ];
          }
          ++ [
            {
              monitor = "*";
              inherit left right;
              center = [ ];
            }
          ];
      };

      modules.hyprland-workspaces = {
        app-icons-show = true;
        active-color = "accent";
        container-bg-color = "bg-surface";
      };
      modules.dashboard.icon-color = "accent";
      modules.systray.button-bg-color = "bg-surface";
      modules.bluetooth = compact;
      # Wayle uses wifi-offline-icon even when no interface is active.
      modules.network = compact // lib.optionalAttrs (!osConfig.systemProfile.isLaptop) {
        wifi-offline-icon = "cm-wired-disconnected-symbolic";
      };
      modules.custom = lib.optional homeVpn (import ./home-vpn.nix { inherit pkgs lib; });
      modules.volume = compact;
      modules.notifications = neutral;
      modules.clock = neutral // {
        icon-show = false;
        format = "%a · %b %d · %I:%M %p";
      };
      modules.battery = neutral // {
        # Last matching threshold wins. Keep the percentage for both states.
        thresholds = [
          { below = 20; icon-color = "status-warning"; label-color = "status-warning"; }
          { below = 5; icon-color = "status-error"; label-color = "status-error"; }
        ];
      };

      # Wayle's default, `loginctl terminate-session $XDG_SESSION_ID`, does
      # nothing here: Wayle runs as a user service, which has no
      # XDG_SESSION_ID. The session is run by UWSM (see
      # desktopEnvironments/hyprland.nix), so ask it to stop.
      modules.dashboard.dropdown-logout-command = "uwsm stop";
    };
  };
}
