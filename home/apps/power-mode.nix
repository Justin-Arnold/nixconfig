# Battery Saver. Follows the power-profiles-daemon profile however it gets
# switched. Power Saver caps the screen at 40%, turns off the keyboard light
# and drops to 60 Hz with no effects (see hyprland/config/power.lua).
# Balanced puts it all back.
{ lib, osConfig, pkgs, ... }:
let
  power-mode = pkgs.writeShellApplication {
    name = "power-mode";
    runtimeInputs = [
      pkgs.brightnessctl
      pkgs.coreutils
      pkgs.glib # gdbus
      pkgs.libnotify
      pkgs.power-profiles-daemon
      pkgs.util-linux # flock
    ];
    # hyprctl comes from the session so it matches the running Hyprland
    text = ''
      usage="usage: power-mode {toggle|follow|apply}"
      run="''${XDG_RUNTIME_DIR:?}"
      state="$run/power-mode"
      saved="$run/power-mode.saved"
      keyboard='*kbd_backlight*'
      screen_cap=40

      # brightnessctl -m info: device,class,current,percent,max
      level() { brightnessctl -m "$@" info 2>/dev/null | cut -d, -f3; }
      percent() { brightnessctl -m info 2>/dev/null | cut -d, -f4 | tr -d %; }

      saver_on() {
        # Remember what to put back
        if [[ ! -e $saved ]]; then
          local screen keys
          screen=$(level)
          keys=$(level -d "$keyboard")
          if [[ -n $screen && $(percent) -gt $screen_cap ]]; then
            brightnessctl -q set "''${screen_cap}%"
          fi
          brightnessctl -q -d "$keyboard" set 0 2>/dev/null || true
          printf '%s %s %s %s\n' "''${screen:--}" "$(level)" "''${keys:--}" "$(level -d "$keyboard")" >"$saved"
        fi
      }

      saver_off() {
        [[ -e $saved ]] || return 0
        local screen screen_set keys keys_set
        read -r screen screen_set keys keys_set <"$saved"
        # Leave it alone if I changed it since
        if [[ $screen != - && $(level) == "$screen_set" ]]; then
          brightnessctl -q set "$screen"
        fi
        if [[ $keys != - && $(level -d "$keyboard") == "$keys_set" ]]; then
          brightnessctl -q -d "$keyboard" set "$keys"
        fi
        rm -f "$saved"
      }

      # Close fd 9 on every return, before the long-lived monitor starts.
      apply() (
        exec 9>"$run/power-mode.lock"
        flock 9
        local profile previous
        profile=$(powerprofilesctl get)
        previous=$(cat "$state" 2>/dev/null || true)
        [[ $profile == "$previous" ]] && return 0

        if [[ $profile == power-saver ]]; then saver_on; else saver_off; fi
        printf '%s\n' "$profile" >"$state"
        # power.lua reads the state file on reload
        if [[ $profile == power-saver || $previous == power-saver ]]; then
          hyprctl reload >/dev/null || true
        fi
      )

      case "''${1:-}" in
        toggle)
          if [[ $(powerprofilesctl get) == power-saver ]]; then
            powerprofilesctl set balanced
            notify-send -a Power -i battery-full "Balanced"
          else
            powerprofilesctl set power-saver
            notify-send -a Power -i battery-low "Battery Saver"
          fi
          apply
          ;;
        apply)
          apply
          ;;
        follow)
          apply
          # Fires on every profile change
          gdbus monitor --system \
            --dest org.freedesktop.UPower.PowerProfiles \
            --object-path /org/freedesktop/UPower/PowerProfiles |
            while read -r _; do apply; done
          ;;
        *)
          echo "$usage" >&2
          exit 64
          ;;
      esac
    '';
  };
in
{
  config = lib.mkIf osConfig.systemProfile.hasGui {
    home.packages = [ power-mode ];

    systemd.user.services.power-mode = {
      Unit = {
        Description = "Battery Saver, following the power profile";
        PartOf = [ "graphical-session.target" ];
        After = [ "graphical-session.target" ];
      };
      Service = {
        ExecStart = "${lib.getExe power-mode} follow";
        Restart = "on-failure";
        RestartSec = 5;
      };
      Install.WantedBy = [ "graphical-session.target" ];
    };
  };
}
