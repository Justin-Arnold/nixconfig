{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.skykeep;
  app = import ./package.nix {
    inherit pkgs;
    photos = cfg.photos.enable;
  };
  skykeep = lib.getExe app;
  session = [ config.wayland.systemd.target ];
  watcher = pkgs.writeShellApplication {
    name = "wayle-reminders";
    runtimeInputs = [ (pkgs.python3.withPackages (p: [ p.pygobject3 ])) ];
    text = ''
      exec python3 ${./reminders.py}
    '';
  };
in
{
  options.skykeep = {
    enable = lib.mkEnableOption "Skykeep and its CLI";
    photos.enable = lib.mkEnableOption "syncing the iCloud Photos index";
    background.enable = lib.mkEnableOption "Skykeep reminder alerts at login";
    bar.enable = lib.mkEnableOption "today's outstanding reminders in Wayle";
    shortcut.enable = lib.mkEnableOption "Super + R for quick reminder capture";
    vicinae = {
      notes.enable = lib.mkEnableOption "Apple Notes search in Vicinae";
      reminders.enable = lib.mkEnableOption "Apple Reminders in Vicinae";
    };
  };

  config = lib.mkIf cfg.enable {
    home.packages = [ app ];

    # Start at login after the first interactive launch. The built-in
    # Open at Login switch would create a second XDG autostart entry.
    systemd.user.services.skykeep = lib.mkIf cfg.background.enable {
      Unit = {
        Description = "Skykeep sync and reminder notifications";
        ConditionPathExists = "${config.xdg.dataHome}/io.github.yashwanthkamireddi.Skykeep/library.db";
        PartOf = session;
        After = session ++ [ "wayle.service" ];
      };
      Service = {
        ExecStart = "${skykeep} --background";
        Restart = "on-failure";
        RestartSec = "10s";
        UMask = "0077";
        LimitCORE = 0;
      };
      Install.WantedBy = session;
    };

    programs.vicinae.extensions =
      lib.optional (cfg.vicinae.notes.enable || cfg.vicinae.reminders.enable)
        (
          import ./vicinae.nix {
            inherit pkgs;
            skykeep = app;
            notes = cfg.vicinae.notes.enable;
            reminders = cfg.vicinae.reminders.enable;
          }
        );

    xdg.desktopEntries.skykeep-add-reminder = lib.mkIf cfg.vicinae.reminders.enable {
      name = "New Apple Reminder";
      exec = "${skykeep} --new reminder";
      icon = "io.github.yashwanthkamireddi.Skykeep.Reminders";
      categories = [ "Office" ];
      settings.Keywords = "iCloud;Skykeep;quick;add;task;";
    };

    wayland.windowManager.hyprland.extraConfig = lib.mkIf cfg.shortcut.enable (
      lib.mkAfter ''
        hl.bind(require("hyprland.data.keybindings").main_mod .. " + R",
          hl.dsp.exec_cmd("${skykeep} --new reminder"), { description = "Add Apple reminder" })
      ''
    );

    services.wayle.settings.modules.custom = lib.mkIf cfg.bar.enable [
      {
        id = "reminders";
        mode = "watch";
        command = "exec ${lib.getExe watcher}";
        restart-policy = "on-exit";
        hide-if-empty = true;
        left-click = "${skykeep} --app reminders";
        icon-name = "tb-check-symbolic";
        icon-color = "accent";
        label-color = "fg-default";
        button-bg-color = "accent-subtle";
      }
    ];
  };
}
