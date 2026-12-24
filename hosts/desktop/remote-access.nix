# Getting at the desktop from the laptop over the home VPN. SSH for a shell
# and for waypipe, and VNC of one display through an SSH tunnel, which
# desktop-screen on the laptop sets up (home/apps/desktop-screen.nix). VNC
# only listens on a socket in my runtime dir, never on the network.
{ config, lib, pkgs, ... }:
let
  inherit (config.systemProfile) username displays;

  # Shares one display, picked by its name in systemProfile.displays, until
  # the viewer disconnects. hyprctl comes from the session so it matches the
  # running Hyprland.
  serve = pkgs.writeShellApplication {
    name = "desktop-screen-serve";
    runtimeInputs = [ pkgs.wayvnc pkgs.jq ];
    text = ''
      case "''${1:-}" in
      ${lib.concatMapStrings (d: ''
        ${d.name}) want=${lib.escapeShellArg d.output} ;;
      '') displays}
        *) echo "No display named ''${1:-}" >&2; exit 1 ;;
      esac

      output=$(hyprctl monitors -j | jq -r --arg want "$want" '
        .[] | select(.name == $want or (("desc:" + .description) | startswith($want))) | .name' | head -n1)
      if [ -z "$output" ]; then
        echo "The $1 display isn't connected" >&2
        exit 1
      fi

      run=''${RUNTIME_DIRECTORY:?}
      exec wayvnc --unix-socket --exit-on-disconnect --output="$output" \
        --socket="$run/ctl" "$run/vnc.sock"
    '';
  };

  # What the laptop runs over SSH: starts the share and prints its socket.
  start = pkgs.writeShellApplication {
    name = "desktop-screen-start";
    text = ''
      display=''${1:?usage: desktop-screen-start <display>}
      unit="wayvnc@$display.service"
      if ! systemctl --user start "$unit"; then
        echo "Nobody's logged in to the desktop, so there's no screen to share. waypipe still works." >&2
        exit 1
      fi

      sock="''${XDG_RUNTIME_DIR:?}/wayvnc-$display/vnc.sock"
      for _ in $(seq 50); do
        if [ -S "$sock" ]; then
          echo "$sock"
          exit 0
        fi
        systemctl --user is-active --quiet "$unit" || break
        sleep 0.1
      done
      journalctl --user --unit "$unit" --lines 5 --output cat >&2
      exit 1
    '';
  };
in
{
  services.openssh = {
    enable = true;
    settings = {
      PasswordAuthentication = false;
      KbdInteractiveAuthentication = false;
      PermitRootLogin = "no";
      AllowUsers = [ username ];
    };
  };

  users.users.${username}.openssh.authorizedKeys = {
    # The laptop's dedicated login key is held by the 1Password SSH agent.
    keyFiles = [ ../macbook/desktop.pub ];

    # My keys on GitHub, so whichever one the MacBook pushes with gets in too.
    # The middle one is the Mac Mini key, ~/.ssh/id_ed25519 here.
    keys = [
      "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKYu/uoIOEs8V+3yzEmGQ/y6KbmTWFqr+YDHoh25OZAD"
      "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA80MbGDPmyq9NruBH2oS0vVzFDXSH0oT+YqxrIW89Da hello@justin-arnold.com"
      "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJTsFVVq2TaFtLaITiKwIHvxXHnhXBdg9a1pY8GdNJIT"
    ];
  };

  environment.systemPackages = [ start ];

  home-manager.users.${username} = {
    systemd.user.services."wayvnc@" = {
      Unit = {
        Description = "VNC of the %i display";
        # Only into a session that's already running
        Requisite = [ "graphical-session.target" ];
        After = [ "graphical-session.target" ];
        PartOf = [ "graphical-session.target" ];
      };
      Service = {
        ExecStart = "${lib.getExe serve} %i";
        RuntimeDirectory = "wayvnc-%i";
        RuntimeDirectoryMode = "0700";
      };
    };
  };
}
