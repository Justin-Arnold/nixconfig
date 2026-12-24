{ pkgs, ... }:
let
  # Ignore logging errors so they never prevent suspend or resume.
  logger = "-${pkgs.python3}/bin/python3 -I ${./suspend-battery.py}";
in
{
  systemd.services.systemd-suspend = {
    overrideStrategy = "asDropin";
    serviceConfig = {
      ExecStartPre = "${logger} before";
      ExecStopPost = "${logger} after";
    };
  };

  services.logrotate.settings.suspend-battery = {
    files = "/var/log/suspend-battery.log";
    frequency = "monthly";
    rotate = 6;
    missingok = true;
    notifempty = true;
  };
}
