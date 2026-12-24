{ config, lib, pkgs, ... }:
let
  tomat = lib.getExe config.services.tomat.package;
  tomatConfig = config.home.file."${config.xdg.configHome}/tomat/config.toml".source;

  # Tomat's toggle starts a session when idle, and skip advances in both
  # directions. Only do what the launcher and bar buttons advertise.
  control = pkgs.writeShellScript "pomodoro-control" ''
    set -euo pipefail
    state="$("${tomat}" status | ${lib.getExe pkgs.jq} -r .class)"
    case "$1:$state" in
      *:idle) echo "No Pomodoro running" ;;
      skip:*break*) echo "Already on a break" ;;
      *) exec ${tomat} "$1" ;;
    esac
  '';

  # In silent mode Vicinae closes the launcher and shows the first line
  # of output, if any, as a brief confirmation.
  script = title: icon: command: {
    executable = true;
    text = ''
      #!${pkgs.runtimeShell}
      # @vicinae.schemaVersion 1
      # @vicinae.title ${title}
      # @vicinae.packageName Pomodoro
      # @vicinae.keywords ["pomo", "pomodoro", "tomat", "timer"]
      # @vicinae.icon ${icon}
      # @vicinae.mode silent
      exec ${command} 2>&1
    '';
  };
in
{
  services.tomat = {
    enable = true;
    settings = {
      timer = {
        work = 25;
        break = 5;
        long_break = 15;
        sessions = 4;
        auto_advance = "to-break";
      };
      notification = {
        enabled = true;
        break_message = "Break over. Resume when you're ready for the next Pomodoro.";
      };
      display = {
        text_format = "{state}{icon}{time} {session}";
        text_format_idle = "";
        icons = {
          play = "";
          pause = "Paused · ";
          work = "";
          break = "Break ";
          long_break = "Long break ";
        };
      };
    };
  };

  xdg.dataFile = {
    "vicinae/scripts/pomodoro-start.sh" = script "Start Pomodoro (25 min)" "🍅" "${tomat} -q start";
    "vicinae/scripts/pomodoro-deep.sh" = script "Start Deep Work (50 min)" "🎯" "${tomat} -q start --work 50";
    "vicinae/scripts/pomodoro-toggle.sh" = script "Pause / Resume Pomodoro" "⏯️" "${control} toggle";
    "vicinae/scripts/pomodoro-break.sh" = script "Skip to Break" "☕" "${control} skip";
    "vicinae/scripts/pomodoro-stop.sh" = script "Stop Pomodoro" "⏹️" "${tomat} stop";
  };

  services.wayle.settings.modules.custom = [
    {
      id = "pomodoro";
      mode = "watch";
      # Wayle hides the whole button on an empty line. Tomat's default
      # JSON still has a tooltip and other fields while idle.
      # Tomat reads the format at startup. Include the config path so
      # Wayle restarts just the watchers when the format changes.
      command = "TOMAT_CONFIG=${tomatConfig} exec ${tomat} watch --output plain --interval 1";
      restart-policy = "on-exit";
      hide-if-empty = true;
      icon-show = false;
      label-color = "fg-default";
      button-bg-color = "accent-subtle";
      tooltip-format = "Click to pause or resume · Right-click to skip to break";
      left-click = "${control} toggle";
      right-click = "${control} skip";
    }
  ];
}
