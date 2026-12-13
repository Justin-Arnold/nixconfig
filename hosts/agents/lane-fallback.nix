# lane-fallback: when Claude Code or Codex runs out of its plan's allowance
# partway through an issue, moves the issue to its class's next lane in the
# routing table (scripts/agents/routing.json, resolved by ./routing.nix),
# with the next lane's effort and reviewer, and says so on the issue.
# Paperclip on its own would hold the issue until that plan resets. See
# lane-fallback/lane-fallback.py.
#
# ./paperclip-events.nix starts it within seconds of a run failing, and a
# timer sweeps every 15 minutes anyway. It acts with the coordinator's
# Paperclip key, since moving issues is the coordinator's job, reaches only
# Paperclip on loopback, and runs as a throwaway user.
{ config, lib, pkgs, ... }:
let
  cfg = config.agents.laneFallback;
  routing = pkgs.writeText "routing.json" (builtins.toJSON cfg.routing);
in
{
  options.agents.laneFallback = {
    enable = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Whether lane-fallback moves issues down their lanes. It uses the coordinator's Paperclip key from SOPS.";
    };

    routing = lib.mkOption {
      type = lib.types.attrs;
      internal = true;
      description = "The routing table, resolved by ./routing.nix in ./agents.nix.";
    };
  };

  config = lib.mkIf cfg.enable {
    # The coordinator's own key, under a name of this service's.
    sops.secrets."lane-fallback/paperclip-key".key = "hermes/coordinator/paperclip-key";

    systemd.services.lane-fallback = {
      description = "Move issues down their lanes when an agent's plan runs out";
      after = [ "podman-paperclip.service" ];
      environment = {
        PAPERCLIP_URL = "http://127.0.0.1:${toString config.roles.paperclip.port}";
        ROUTING = "${routing}";
      };
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${lib.getExe pkgs.python3} -I ${./lane-fallback/lane-fallback.py}";
        TimeoutStartSec = "3min";
        DynamicUser = true;
        StateDirectory = "lane-fallback";
        LoadCredential = [ "paperclip-key:${config.sops.secrets."lane-fallback/paperclip-key".path}" ];
        UMask = "0077";
        NoNewPrivileges = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        PrivateTmp = true;
        PrivateDevices = true;
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectKernelLogs = true;
        ProtectControlGroups = true;
        ProtectClock = true;
        ProtectHostname = true;
        ProtectProc = "invisible";
        ProcSubset = "pid";
        IPAddressAllow = [ "localhost" ];
        IPAddressDeny = [ "any" ];
        RestrictAddressFamilies = [ "AF_INET" "AF_INET6" "AF_UNIX" ];
        RestrictNamespaces = true;
        RestrictRealtime = true;
        RestrictSUIDSGID = true;
        LockPersonality = true;
        MemoryDenyWriteExecute = true;
        SystemCallArchitectures = "native";
        SystemCallFilter = [ "@system-service" "~@privileged" ];
        CapabilityBoundingSet = "";
      };
    };

    systemd.timers.lane-fallback = {
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "*:0/15";
        RandomizedDelaySec = "1min";
      };
    };
  };
}
