# The M1 Max has apple-cpufreq but no CPU driver in power-profiles-daemon.
# Follow the same system bus profile as Wayle and home/apps/power-mode.nix.
{ pkgs, lib, ... }:
let
  cpufreq = "/sys/devices/system/cpu/cpufreq";
  limits = pkgs.writeShellApplication {
    name = "macbook-cpu-power";
    runtimeInputs = [ pkgs.coreutils pkgs.glib pkgs.power-profiles-daemon ];
    text = builtins.readFile ./cpu-power.sh;
  };
in
{
  systemd.services.macbook-cpu-power = {
    description = "Limit MacBook performance cores in Battery Saver";
    wantedBy = [ "graphical.target" ];
    wants = [ "power-profiles-daemon.service" ];
    after = [ "power-profiles-daemon.service" ];
    serviceConfig = {
      ExecStart = "${lib.getExe limits} follow";
      ExecStopPost = "${lib.getExe limits} restore";
      Restart = "always";
      RestartSec = 5;
      RuntimeDirectory = "macbook-cpu-power";
      WorkingDirectory = cpufreq;

      NoNewPrivileges = true;
      ProtectSystem = "strict";
      ProtectHome = true;
      PrivateDevices = true;
      RestrictAddressFamilies = [ "AF_UNIX" ];
      ReadOnlyPaths = [ "/sys" ];
      ReadWritePaths = map (p: "${cpufreq}/${p}/scaling_max_freq") [ "policy2" "policy6" ];
    };
  };

  # The kernel can reset CPU policies across suspend.
  powerManagement.resumeCommands = ''
    ${pkgs.systemd}/bin/systemctl --no-block try-restart macbook-cpu-power.service
  '';
}
