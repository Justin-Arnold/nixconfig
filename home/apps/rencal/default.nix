{ config, inputs, lib, pkgs, ... }:
let
  rencal = import ./package.nix { inherit inputs pkgs; };
  reader = import ./reader.nix { inherit inputs pkgs; };
  meetings = pkgs.writeShellApplication {
    name = "wayle-meetings";
    runtimeInputs = [ reader pkgs.python3 pkgs.xdg-utils config.programs.vicinae.package ];
    text = ''
      exec python3 ${./meetings.py} "$@"
    '';
  };
  run = lib.getExe meetings;
  session = [ config.wayland.systemd.target ];
in
{
  home.packages = [ rencal meetings ];

  services.wayle.settings.modules = {
    clock = {
      left-click = lib.getExe rencal;
      right-click = "dropdown:calendar";
    };
    custom = [
      {
        id = "meeting";
        mode = "watch";
        command = "exec ${run} watch";
        restart-policy = "on-exit";
        hide-if-empty = true;
        left-click = "${run} join";
        middle-click = "${run} privacy";
        right-click = "${run} pick";
        icon-name = "tb-calendar-time-symbolic";
        icon-map = {
          private = "ld-lock-symbolic";
          offline = "ld-alert-triangle-symbolic";
        };
        icon-color = "accent";
        label-color = "fg-default";
        button-bg-color = "accent-subtle";
      }
    ];
  };

  # All bars share a single read-only Google refresh. The watchers only
  # reread a local snapshot to update the countdown and handle handoffs.
  systemd.user.services.wayle-meetings = {
    Unit = {
      Description = "Read upcoming calls from renCal's connected calendars";
      PartOf = session;
    };
    Service = {
      Type = "oneshot";
      ExecStart = "${run} refresh";
      UMask = "0077";
      TimeoutStartSec = "115s";
    };
  };
  systemd.user.timers.wayle-meetings = {
    Unit = {
      Description = "Keep Wayle meetings current while renCal is closed";
      PartOf = session;
    };
    Timer = {
      OnActiveSec = "5s";
      OnCalendar = "*-*-* *:0/2:00";
      AccuracySec = "5s";
    };
    Install.WantedBy = session;
  };
}
