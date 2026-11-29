# The recipe print service: Justin's recipes on the kitchen printer
# (./recipe-print/print.py). When Home Assistant's model or an agent asks the
# vault service to print one (./notes/notes.py, "Recipes": print_recipe), it
# hands this service the recipe, scaled and with what's being tried put in.
# Only the vault service can reach its socket.
#
# It lays the recipe out as a page to cook from (./recipe-print/print.css),
# renders that with WeasyPrint, with no network, and hands the PDF to CUPS
# here. CUPS has one driverless (IPP Everywhere) queue, for the printer, and
# reaches nothing but the printer. It listens only on its socket, which the
# agents can't open, so nothing but this service prints.
#
# The printer is a Brother HL-L2465DW. Its address is reserved in OPNsense
# (Justin's vault, 02. Areas/Homelab/Devices/Brother HL-L2465DW.md).
#
# Gotcha: hardware.printers makes the queue from what the printer says about
# itself (lpadmin -m everywhere) in CUPS's postStart. CUPS is socket-activated,
# so that's on the first print after a boot or a switch, not during the switch.
# If the printer is off then, CUPS fails to start and that print with it; the
# next print tries again.
{ config, lib, pkgs, ... }:
let
  cfg = config.agents.recipePrint;
  notes = config.agents.notes;
  hermes = config.roles.hermesAgents;
  svc = config.systemd.services;
  python = pkgs.python3.withPackages (p: [ p.weasyprint ]);
  # Atkinson Hyperlegible, made to be read at a glance; DejaVu Sans for any
  # character it doesn't have (→).
  fonts = pkgs.makeFontsConf { fontDirectories = [ pkgs.atkinson-hyperlegible pkgs.dejavu_fonts ]; };
in
{
  options.agents.recipePrint = {
    enable = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Whether the vault service can print Justin's recipes on the kitchen printer.";
    };

    address = lib.mkOption {
      type = lib.types.strMatching "[0-9]+\\.[0-9]+\\.[0-9]+\\.[0-9]+";
      default = "10.0.0.103";
      description = "The printer's address on the LAN, reserved for it in OPNsense.";
    };

    queue = lib.mkOption {
      type = lib.types.strMatching "[a-z][a-z0-9-]{0,30}";
      default = "kitchen";
      description = "The printer's CUPS queue.";
    };

    socket = lib.mkOption {
      type = lib.types.str;
      default = "/run/recipe-print/print.sock";
      readOnly = true;
      description = "Where the print service listens, for the vault service.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = notes.enable;
        message = "agents: the recipe print service needs the vault service (agents.notes.enable).";
      }
      {
        assertion = svc.recipe-print.serviceConfig.PrivateNetwork && svc.recipe-print.serviceConfig.IPAddressDeny == [ "any" ];
        message = "agents: the recipe print service has no network; it reaches only the vault's and CUPS's sockets.";
      }
      {
        assertion = config.services.printing.listenAddresses == [ ] && !config.services.printing.browsed.enable
          && svc.cups.serviceConfig.IPAddressAllow == [ "localhost" cfg.address ];
        message = "agents: CUPS listens only on its socket, and reaches only the printer.";
      }
      {
        assertion = lib.all (n: lib.elem "-/run/cups" svc."hermes-${n}".serviceConfig.InaccessiblePaths) (lib.attrNames hermes.instances);
        message = "agents: no agent can open CUPS's socket; prints go through the vault service.";
      }
    ];

    services.printing = {
      enable = true;
      listenAddresses = [ ];
      webInterface = false;
      defaultShared = false;
      browsing = false;
      browsed.enable = false;
    };

    hardware.printers = {
      ensurePrinters = [
        {
          name = cfg.queue;
          description = "Kitchen printer (Brother HL-L2465DW)";
          location = "Kitchen";
          deviceUri = "ipp://${cfg.address}/ipp/print";
          model = "everywhere";
          ppdOptions = {
            PageSize = "Letter";
            Duplex = "None";
          };
        }
      ];
      ensureDefaultPrinter = cfg.queue;
    };

    users.users.recipe-print = {
      isSystemUser = true;
      group = "recipe-print";
    };
    users.groups.recipe-print = { };
    # Who can hand it a recipe: the vault service.
    users.groups.recipe-print-clients = { };
    users.users.notes.extraGroups = [ "recipe-print-clients" ];

    systemd.sockets.recipe-print = {
      description = "The recipe print service's socket, for the vault service";
      wantedBy = [ "sockets.target" ];
      listenStreams = [ cfg.socket ];
      socketConfig = {
        SocketUser = "recipe-print";
        SocketGroup = "recipe-print-clients";
        SocketMode = "0660";
        DirectoryMode = "0755";
      };
    };

    systemd.services = {
      recipe-print = {
        description = "Prints Justin's recipes on the kitchen printer";
        requires = [ "recipe-print.socket" ];
        after = [ "recipe-print.socket" "cups.socket" ];
        wants = [ "cups.socket" ];
        path = [ config.services.printing.package ];
        environment = {
          PRINT_QUEUE = cfg.queue;
          CUPS_SERVER = "/run/cups/cups.sock";
          FONTCONFIG_FILE = fonts;
          XDG_CACHE_HOME = "/var/cache/recipe-print";
        };
        serviceConfig = {
          ExecStart = "${python}/bin/python3 -I ${./recipe-print}/print.py";
          Restart = "always";
          RestartSec = "5s";
          User = "recipe-print";
          Group = "recipe-print";
          CacheDirectory = "recipe-print";
          MemoryMax = "512M";
          UMask = "0077";
          NoNewPrivileges = true;
          ProtectSystem = "strict";
          ProtectHome = true;
          PrivateTmp = true;
          PrivateDevices = true;
          PrivateNetwork = true;
          ProtectKernelTunables = true;
          ProtectKernelModules = true;
          ProtectKernelLogs = true;
          ProtectControlGroups = true;
          ProtectClock = true;
          ProtectHostname = true;
          ProtectProc = "invisible";
          ProcSubset = "pid";
          IPAddressDeny = [ "any" ];
          RestrictAddressFamilies = [ "AF_UNIX" ];
          RestrictNamespaces = true;
          RestrictRealtime = true;
          RestrictSUIDSGID = true;
          LockPersonality = true;
          # Not MemoryDenyWriteExecute: WeasyPrint reaches Pango through
          # cffi, whose callbacks can need memory that's written then run.
          SystemCallArchitectures = "native";
          SystemCallFilter = [ "@system-service" "~@privileged" ];
          CapabilityBoundingSet = "";
        };
      };

      # CUPS reaches the printer and nothing else on the network.
      cups.serviceConfig = {
        IPAddressAllow = [ "localhost" cfg.address ];
        IPAddressDeny = [ "any" ];
      };

      notes = {
        wants = [ "recipe-print.socket" ];
        after = [ "recipe-print.socket" ];
        environment.NOTES_PRINT_SOCKET = cfg.socket;
      };
    } // lib.genAttrs (map (n: "hermes-${n}") (lib.attrNames hermes.instances)) (_: {
      serviceConfig.InaccessiblePaths = [ "-/run/cups" ];
    });
  };
}
