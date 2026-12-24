# The pull: gadoe-mirror-pull.service copies GaDOE's instances into /srv/mirror (pull.sh), with
# the VPN up only while it runs (gadoe-mirror-vpn.service, stopped once nothing needs it).
#
# The VPN takes none of the routes or DNS servers GaDOE pushes: one of them is 172.17.0.0/16,
# and the mirror needs only the two servers. It adds a /32 route to each and reaches them by
# address, with their host keys pinned, so no DNS is involved. GaDOE's specifics (gateway,
# names, addresses, host keys) are in secrets/hosts/gadoe-mirror.yaml, since nixconfig is public.
{ config, lib, pkgs, ... }:
let
  facts = import ./facts.nix;
  secrets = config.sops.secrets;

  # What's copied from each instance, relative to /var/www/html, and how its database login is
  # read. The previews' snapshot.sh asks for the same paths (the monorepo's
  # previews/instances.yaml, products.<product>.config_files and file_dirs).
  instances = {
    satchel-gaprd = {
      configPaths = [ "src/sparklsalt_config.php" ];
      filePaths = [ "src/filestore" ];
      configFile = "src/sparklsalt_config.php";
      configVar = "CFG";
      defaultDb = "sparklsalt";
      routines = "yes";
    };
    cureum-inspireprd = {
      configPaths = [ "src/config/" ];
      filePaths = [ "user-files" "src/logos" "src/bgd-imgs" "src/cached" "src/bulk_import_collection_data" "src/extra/vendor" ];
      configFile = "src/config/config.php";
      configVar = "CONST";
      defaultDb = "district_portal";
      # dpuser can't read the 3 procedures' bodies (no SHOW_ROUTINE), so the dump leaves them
      # out and the previews add them from the monorepo (previews/cureum/routines.sql).
      routines = "no";
    };
  };
  instancesJson = pkgs.writeText "gadoe-mirror-instances.json" (builtins.toJSON instances);
  # Pull order within each phase (Nix sorts attribute names): Satchel's 4.6 GB database before
  # Cureum's 17 GB one, so the smaller copy is ready first.
  order = [ "satchel-gaprd" "cureum-inspireprd" ];

  pull = pkgs.writeShellApplication {
    name = "gadoe-mirror-pull";
    runtimeInputs = with pkgs; [ coreutils gawk gnugrep gzip jq openssh rsync sshpass ];
    # SC2016: jq filters are single-quoted on purpose. SC2054: the comma is inside one ssh
    # option (PreferredAuthentications=password,keyboard-interactive).
    excludeShellChecks = [ "SC2016" "SC2054" ];
    text = builtins.readFile ./pull.sh;
  };

  health = pkgs.writeShellApplication {
    name = "gadoe-mirror-health";
    runtimeInputs = with pkgs; [ coreutils curl jq systemd ];
    text = builtins.readFile ./health.sh;
  };

  # After openfortivpn starts: wait for the tunnel, then route only the two servers through it.
  vpnUp = pkgs.writeShellApplication {
    name = "gadoe-mirror-vpn-up";
    runtimeInputs = with pkgs; [ coreutils gawk gnugrep iproute2 ];
    text = ''
      for _ in $(seq 1 60); do
        if ip -4 addr show dev ${vpnIf} 2>/dev/null | grep -q 'inet '; then
          awk '{ print $2 }' ${secrets.servers.path} | while read -r ip; do
            ip route replace "$ip/32" dev ${vpnIf}
            echo "route $ip/32 via ${vpnIf}"
          done
          exit 0
        fi
        sleep 1
      done
      echo "The VPN didn't come up within 60 s" >&2
      exit 1
    '';
  };
  vpnIf = "gadoe0";
in
{
  users.groups.${facts.pullUser} = { };
  users.users.${facts.pullUser} = {
    isSystemUser = true;
    group = facts.pullUser;
    home = "/var/lib/gadoe-mirror";
  };

  # The copies are the pull user's; mirror-read reads them through the group.
  systemd.tmpfiles.rules = [
    "d ${facts.mirrorRoot} 0750 ${facts.pullUser} ${facts.pullUser} -"
  ];

  boot.kernelModules = [ "ppp_generic" "ppp_async" ];

  sops.secrets = {
    "vpn/gateway" = { };
    "vpn/port" = { };
    "vpn/username" = { };
    "vpn/password" = { };
    "vpn/trusted-cert" = { };
    "sparklsalt/password" = { owner = facts.pullUser; };
    servers = { owner = facts.pullUser; };
    known-hosts = { owner = facts.pullUser; };
  };

  # openfortivpn's own config, rendered at activation; root only.
  sops.templates."openfortivpn.conf".content = ''
    host = ${config.sops.placeholder."vpn/gateway"}
    port = ${config.sops.placeholder."vpn/port"}
    username = ${config.sops.placeholder."vpn/username"}
    password = ${config.sops.placeholder."vpn/password"}
    # The gateway's certificate is a public CA's (GoDaddy, *.doe.k12.ga.us on 2026-12-15), so
    # it's checked against the system's CAs; trusted-cert stays a placeholder of zeros unless
    # GaDOE moves to one only a pin can trust.
    ca-file = /etc/ssl/certs/ca-certificates.crt
    trusted-cert = ${config.sops.placeholder."vpn/trusted-cert"}
    set-routes = 0
    set-dns = 0
    pppd-use-peerdns = 0
    pppd-ifname = ${vpnIf}
  '';

  systemd.services.gadoe-mirror-vpn = {
    description = "GaDOE's SSL-VPN, for gadoe-mirror-pull only";
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];
    unitConfig.StopWhenUnneeded = true;
    serviceConfig = {
      Type = "simple";
      ExecStart = "${pkgs.openfortivpn}/bin/openfortivpn -c ${config.sops.templates."openfortivpn.conf".path}";
      ExecStartPost = "${vpnUp}/bin/gadoe-mirror-vpn-up";
      TimeoutStartSec = "90s";
      Restart = "no";
    };
  };

  systemd.services.gadoe-mirror-pull = {
    description = "Copy GaDOE's CGLT instances into ${facts.mirrorRoot}";
    requires = [ "gadoe-mirror-vpn.service" ];
    after = [ "gadoe-mirror-vpn.service" ];
    # A switch must not cut short a pull of several hours.
    restartIfChanged = false;
    environment = {
      MIRROR_TAGS = lib.concatStringsSep " " order;
      MIRROR_ROOT = facts.mirrorRoot;
      MIRROR_INSTANCES = "${instancesJson}";
      MIRROR_SERVERS = secrets.servers.path;
      MIRROR_KNOWN_HOSTS = secrets.known-hosts.path;
      MIRROR_PASSWORD_FILE = secrets."sparklsalt/password".path;
      MIRROR_REMOTE_DB = "${./remote-db.sh}";
    };
    unitConfig = {
      RequiresMountsFor = facts.mirrorRoot;
      # A dropped VPN or a stalled rsync is retried; a refused password (exit 10) or a VPN that
      # won't connect (a failed dependency) isn't.
      StartLimitIntervalSec = "6h";
      StartLimitBurst = 6;
    };
    serviceConfig = {
      Type = "oneshot";
      User = facts.pullUser;
      Group = facts.pullUser;
      ExecStart = "${pull}/bin/gadoe-mirror-pull";
      # The first pull is about 57 GB at 3.1 MB/s: five hours or more.
      TimeoutStartSec = "infinity";
      Restart = "on-failure";
      RestartSec = "2min";
      RestartPreventExitStatus = 10;
      StateDirectory = "gadoe-mirror";
      UMask = "0027";
      Nice = 10;
      IOSchedulingClass = "idle";
      ProtectSystem = "strict";
      ReadWritePaths = [ facts.mirrorRoot ];
      PrivateTmp = true;
      NoNewPrivileges = true;
    };
  };

  # A separate timer also notices if the nightly timer was never started.
  sops.secrets."kuma/mirror-push-url" = { };
  systemd.services.gadoe-mirror-health = {
    description = "Report mirror freshness and pull failures to Uptime Kuma";
    after = [ "network-online.target" "gadoe-mirror-pull.timer" ];
    wants = [ "network-online.target" ];
    environment.MIRROR_ROOT = facts.mirrorRoot;
    serviceConfig = {
      Type = "oneshot";
      User = facts.pullUser;
      LoadCredential = "push-url:${secrets."kuma/mirror-push-url".path}";
      ExecStart = "${health}/bin/gadoe-mirror-health ${lib.escapeShellArgs order}";
      TimeoutStartSec = "90s";
      NoNewPrivileges = true;
      PrivateTmp = true;
      ProtectHome = true;
      ProtectSystem = "strict";
    };
  };
  systemd.timers.gadoe-mirror-health = {
    wantedBy = lib.optional config.gadoeMirror.nightly "timers.target";
    timerConfig = {
      OnBootSec = "2min";
      OnUnitActiveSec = "5min";
      AccuracySec = "15s";
    };
  };

  # 01:30 New York time, so the copies are fresh for cglt-previews' snapshots at 04:15 EST.
  systemd.timers.gadoe-mirror-pull = {
    wantedBy = lib.optional config.gadoeMirror.nightly "timers.target";
    timerConfig = {
      OnCalendar = "*-*-* 01:30:00 America/New_York";
      Persistent = false;
    };
  };

  environment.systemPackages = [ pull pkgs.openfortivpn ];
}
