{
  config,
  inputs,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.deskport;
  viewer = import ./package.nix { inherit inputs pkgs; };

  # Qt reads these after the writable user and per-device profiles. Those
  # also contain the local identity and pairing state. Never manage them.
  defaults = (pkgs.formats.ini { }).generate "DeskPort.conf" {
    General = {
      # Before v3, the migration in streamingpreferences.cpp forces
      # system key capture back to Always on the first run.
      defaultver = 3;
      capturesyskeys = 0; # Never
      sharedClipboard = true;
      remoteAudio = true;
      hostaudio = false;
      adaptiveResolution = true;
      desktopAdjustment = 1;
      windowmode = 1; # Fullscreen desktop, no modesetting
      videodec = 1; # Hardware. The codec itself is negotiated.
      streamingMode = 1; # Game
      smartStreaming = false; # Use the explicit bitrate
      framepacing = false;
      inherit (cfg) width height fps;
      bitrate = cfg.bitrateMbps * 1000;
    };
    host.startAtLogin = false;
    web.enabled = false;
  };
  app = pkgs.symlinkJoin {
    name = "deskport-viewer-${viewer.version}";
    paths = [ viewer ];
    nativeBuildInputs = [
      pkgs.makeWrapper
      pkgs.desktop-file-utils
    ];
    postBuild = ''
      entry=share/applications/io.github.keithxc.DeskPort.desktop
      unlink "$out/bin/deskport"
      unlink "$out/$entry"
      install -Dm644 ${defaults} "$out/etc/xdg/DeskPort/DeskPort.conf"
      # QSettings creates the identity on first launch. Use a private
      # umask. OpenGL avoids losing the shell's Wayland surface on recall,
      # while the separate video renderer can still use Vulkan Video.
      makeWrapper ${lib.getExe viewer} "$out/bin/deskport" \
        --run 'umask 077' \
        --prefix XDG_CONFIG_DIRS : "$out/etc/xdg" \
        --set-default QT_QPA_PLATFORM wayland \
        --set-default QSG_RHI_BACKEND opengl \
        --set DESKPORT_DISABLE_GLOBAL_SHORTCUT 1
      substitute ${viewer}/"$entry" "$out/$entry" \
        --replace-fail 'Exec=deskport' "Exec=$out/bin/deskport"
      desktop-file-validate "$out/$entry"
    '';
    meta.mainProgram = "deskport";
  };
in
{
  options.deskport = {
    enable = lib.mkEnableOption "the DeskPort viewer";
    shortcut.enable = lib.mkEnableOption "Super + apostrophe to launch, hide or recall DeskPort";
    width = lib.mkOption {
      type = lib.types.ints.positive;
      default = 1920;
      description = "Fallback width without adaptive sizing.";
    };
    height = lib.mkOption {
      type = lib.types.ints.positive;
      default = 1080;
      description = "Fallback height without adaptive sizing.";
    };
    fps = lib.mkOption {
      type = lib.types.ints.positive;
      default = 60;
      description = "Requested frames per second.";
    };
    bitrateMbps = lib.mkOption {
      type = lib.types.ints.between 5 100;
      default = 80;
      description = "LAN video bitrate in Mbps.";
    };
  };

  config = lib.mkIf cfg.enable {
    home.packages = [ app ];

    # Bind after hyprland.init so the hotkey hints record it.
    wayland.windowManager.hyprland.extraConfig = lib.mkIf cfg.shortcut.enable (
      lib.mkAfter ''
        hl.bind(require("hyprland.data.keybindings").main_mod .. " + apostrophe",
          hl.dsp.exec_cmd("${lib.getExe app}"), { description = "Toggle DeskPort viewer" })
      ''
    );
  };
}
