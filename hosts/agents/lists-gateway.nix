# The lists gateway: Home Assistant's way to Justin's lists in the vault
# (./notes/notes.py, "Lists"). HA's fixed sentences ("add milk") and its local
# model's tools (starting a list, fixing a misheard name, ...) call it with
# rest_command, and speak or read the sentence it answers with. See
# lists-gateway/gateway.py. HA's side is a package, kept here in
# lists-gateway/home-assistant/ and copied into HA by hand; the lists-gateway
# check holds it to the operations the gateway takes.
#
# It's the one caller of the vault service that isn't an agent, and it may
# use only the list operations (NOTES_LIST_CALLERS in ./notes.nix), so it
# can't read or change any other note. It listens on loopback, behind nginx
# at lists.lab118.xyz (./endpoints.nix), which lets in only Home Assistant's
# address. Each client has its own key (SOPS lists/keys/<client>), and every
# change says in its commit which client it was for. It reaches nothing but
# the vault's socket.
#
# The keys come first, before this is turned on:
#   sops set secrets/hosts/agents.yaml '["lists"]["keys"]["ha"]' "\"$(openssl rand -hex 32)\""
# and the same value goes in Home Assistant's secrets.yaml (Justin's vault,
# 02. Areas/Homelab/Hosts/home-assistant.md, "Lists").
{ config, lib, pkgs, ... }:
let
  cfg = config.agents.lists;
  notes = config.agents.notes;
  unit = config.systemd.services.lists-gateway.serviceConfig;
  keyOf = client: "lists/keys/${client}";
in
{
  options.agents.lists = {
    enable = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Whether Home Assistant reaches Justin's lists through the gateway. Each client's key has to be in SOPS first (lists/keys/<client>).";
    };

    name = lib.mkOption {
      type = lib.types.str;
      default = "lists.lab118.xyz";
      description = "The gateway's name, which AdGuard points at this VM. It has no public record.";
    };

    port = lib.mkOption {
      type = lib.types.port;
      default = 8650;
      description = "The gateway's port on loopback, behind nginx.";
    };

    uid = lib.mkOption {
      type = lib.types.int;
      default = 3391;
      readOnly = true;
      description = "The gateway's uid: how the vault service knows it on its socket.";
    };

    clients = lib.mkOption {
      type = lib.types.listOf (lib.types.strMatching "[a-z0-9-]{1,32}");
      default = [ "ha" ];
      description = "The gateway's clients, each with its key in SOPS as lists/keys/<client>. A change's commit says which client it was for.";
    };

    allow = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "10.0.0.200" ];
      description = "The addresses nginx lets reach the gateway's API: Home Assistant's VM.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = notes.enable;
        message = "agents: the lists gateway needs the vault (agents.notes.enable).";
      }
      {
        assertion = cfg.clients != [ ] && cfg.allow != [ ];
        message = "agents: the lists gateway needs a client and an address to let in.";
      }
      {
        # It holds keys that can change Justin's lists; loopback, where nginx
        # comes from, is all it needs.
        assertion = unit.IPAddressAllow == [ "localhost" ] && unit.IPAddressDeny == [ "any" ];
        message = "agents: the lists gateway reaches only loopback (IPAddressAllow localhost, IPAddressDeny any).";
      }
    ];

    sops.secrets = lib.genAttrs (map keyOf cfg.clients) (_: { });

    users.users.lists-gateway = {
      isSystemUser = true;
      inherit (cfg) uid;
      group = "lists-gateway";
      # The vault's socket. The service lets this uid use the list operations only.
      extraGroups = [ "notes-clients" ];
    };
    users.groups.lists-gateway = { };

    systemd.services.lists-gateway = {
      description = "Home Assistant's way to Justin's lists in the vault";
      wantedBy = [ "multi-user.target" ];
      wants = [ "notes.socket" ];
      after = [ "notes.socket" ];
      environment = {
        LISTS_LISTEN = "127.0.0.1:${toString cfg.port}";
        NOTES_SOCKET = notes.socket;
        LISTS_CLIENTS = lib.concatStringsSep "," cfg.clients;
      };
      serviceConfig = {
        ExecStart = "${lib.getExe pkgs.python3} -I ${./lists-gateway/gateway.py}";
        Restart = "always";
        RestartSec = "5s";
        User = "lists-gateway";
        Group = "lists-gateway";
        LoadCredential = map (client: "${client}:${config.sops.secrets.${keyOf client}.path}") cfg.clients;
        MemoryMax = "256M";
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
  };
}
