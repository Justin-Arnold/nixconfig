# Only the desktop takes snapshots. Run as the owner of the checkouts, including
# for SQLite's online backups. Nothing here needs root or a network connection.
{ pkgs, ... }:
let
  password = pkgs.writeShellScript "desktop-snapshots-password" ''
    exec ${pkgs.age}/bin/age -d -i "$HOME/.config/sops/age/keys.txt" \
      "$HOME/.local/state/desktop-snapshots/password.age"
  '';
  snapshots = pkgs.writeShellApplication {
    name = "desktop-snapshots";
    runtimeInputs = with pkgs; [ age coreutils openssl restic sqlite util-linux ];
    runtimeEnv.RESTIC_PASSWORD_COMMAND = "${password}";
    text = builtins.readFile ./snapshots.sh;
  };
in
{
  home.packages = [ snapshots ];

  systemd.user.services.desktop-snapshots = {
    Unit.Description = "Encrypted local snapshots of development work and Codex and Claude history";
    Service = {
      Type = "oneshot";
      ExecStart = "${snapshots}/bin/desktop-snapshots backup";
      UMask = "0077";
      Nice = 10;
      IOSchedulingClass = "idle";
      NoNewPrivileges = true;
      RestrictAddressFamilies = "AF_UNIX";
    };
  };
  systemd.user.timers.desktop-snapshots = {
    Unit.Description = "Snapshot the desktop every four hours";
    Timer = {
      OnCalendar = "*-*-* 00/4:00:00";
      Persistent = true;
    };
    Install.WantedBy = [ "timers.target" ];
  };
}
