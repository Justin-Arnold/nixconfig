# Dim, lock and suspend when the laptop's left alone
{ config, lib, osConfig, pkgs, ... }:
let
  # Exits 0 when on battery
  onBattery = pkgs.writeShellScript "on-battery" ''
    for supply in /sys/class/power_supply/*; do
      if [ "$(cat "$supply/type" 2>/dev/null)" = Mains ] \
        && [ "$(cat "$supply/online" 2>/dev/null)" = 1 ]; then
        exit 1
      fi
    done
  '';

  keyboard = "brightnessctl -d '*kbd_backlight*'";
  # Dispatchers are Lua with the Lua config
  dpms = action: ''hyprctl dispatch "hl.dsp.dpms({ action = '${action}' })"'';
in
{
  config = lib.mkIf osConfig.systemProfile.hasGui {
    services.hypridle = {
      enable = true;
      settings = {
        general = {
          lock_cmd = "pidof hyprlock || hyprlock";
          before_sleep_cmd = "loginctl lock-session";
          after_sleep_cmd = dpms "on" + lib.optionalString (config.systemd.user.services ? wayle-meetings)
            "; ${pkgs.systemd}/bin/systemctl --user start --no-block wayle-meetings.service";
        };

        listener = [
          # Dim and keyboard light off at 2.5 min
          {
            timeout = 150;
            on-timeout = "brightnessctl -s set 10%";
            on-resume = "brightnessctl -r";
          }
          {
            timeout = 150;
            on-timeout = "${keyboard} -s set 0";
            on-resume = "${keyboard} -r";
          }
          # Lock at 5 min, screen off 30s later
          {
            timeout = 300;
            on-timeout = "loginctl lock-session";
          }
          {
            timeout = 330;
            on-timeout = dpms "off";
            on-resume = dpms "on";
          }
          # Suspend at 15 min, only on battery
          {
            timeout = 900;
            on-timeout = "${onBattery} && systemctl suspend";
          }
        ];
      };
    };
  };
}
