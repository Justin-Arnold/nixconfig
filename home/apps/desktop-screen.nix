# desktop-screen [display] [wlvncc options]: one of the desktop's displays in
# a window, through SSH. center, left or right, named as in the desktop's
# systemProfile. The desktop stops sharing when the window closes
# (hosts/desktop/remote-access.nix).
{ pkgs, ... }:
let
  desktopScreen = pkgs.writeShellApplication {
    name = "desktop-screen";
    runtimeInputs = [ pkgs.openssh pkgs.wlvncc pkgs.coreutils ];
    text = ''
      display=''${1:-center}
      case "$display" in
        "" | *[!a-z0-9-]*)
          echo "usage: desktop-screen [display] [wlvncc options]" >&2
          exit 2
          ;;
      esac
      shift || true

      # One connection for all of it, so 1Password only asks once
      ctl=$(mktemp -u "''${XDG_RUNTIME_DIR:-/tmp}/desktop-screen.XXXXXX")
      ssh -fNM -S "$ctl" desktop
      trap 'ssh -S "$ctl" -O exit desktop 2>/dev/null || true' EXIT

      sock=$(ssh -S "$ctl" desktop desktop-screen-start "$display")

      port=5901
      until ssh -S "$ctl" -O forward -L "127.0.0.1:$port:$sock" desktop 2>/dev/null; do
        port=$((port + 1))
        if [ "$port" -gt 5909 ]; then
          echo "No free local port from 5901 to 5909" >&2
          exit 1
        fi
      done

      wlvncc "$@" 127.0.0.1 "$port"
    '';
  };
in
{
  home.packages = [ desktopScreen ];
}
