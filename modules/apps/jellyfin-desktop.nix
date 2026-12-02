# Jellyfin Desktop, the official Jellyfin app: the server's own web pages, with
# mpv for playback. mpv plays nearly every file itself (HEVC 10-bit, HDR, DTS,
# TrueHD, image subtitles), so the server sends the file as it is. A browser
# can't play those, so the server would have to transcode them.
{ pkgs, lib, config, ... }:

let cfg = config.modules.apps.jellyfin-desktop;
in {
  options.modules.apps.jellyfin-desktop = {
    enable = lib.mkEnableOption "Jellyfin Desktop, the Jellyfin client";
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ pkgs.jellyfin-desktop ];
  };
}
