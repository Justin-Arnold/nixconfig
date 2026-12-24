{ pkgs, lib }:
let
  # Watch NetworkManager so changes made outside Wayle show up too.
  control = pkgs.writeShellApplication {
    name = "wayle-home-vpn";
    runtimeInputs = [ pkgs.networkmanager pkgs.iproute2 pkgs.libnotify pkgs.gnugrep pkgs.coreutils ];
    text = ''
      active() {
        nmcli -g NAME connection show --active | grep -Fxq wg-home
      }

      status() {
        if active; then
          echo '{"text":"VPN on","tooltip":"Home WireGuard is on · Click to disconnect"}'
        else
          echo '{"text":"VPN off","tooltip":"Click to connect to home over WireGuard"}'
        fi
      }

      case "$1" in
        watch)
          status
          stdbuf -oL nmcli monitor | while read -r _; do status; done
          ;;
        toggle)
          if active; then
            action=down
          elif [[ -n $(ip -4 route show exact 10.0.0.0/24) ]]; then
            notify-send "Home VPN" "This network already uses the home subnet. Switch to another network first."
            exit 0
          else
            action=up
          fi
          if ! result=$(nmcli --wait 15 connection "$action" id wg-home 2>&1); then
            notify-send -u critical "Home VPN" "$result"
            exit 1
          fi
          ;;
      esac
    '';
  };
in
{
  id = "home-vpn";
  mode = "watch";
  command = "exec ${lib.getExe control} watch";
  restart-policy = "on-exit";
  left-click = "${lib.getExe control} toggle";
  icon-show = false;
  label-color = "fg-default";
  button-bg-color = "bg-surface";
}
