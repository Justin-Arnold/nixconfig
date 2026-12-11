{ pkgs, lib, osConfig, ... }:

{
  # No arm64 Linux build. On the macbook I just use app.slack.com in Zen.
  config = lib.mkIf (osConfig.systemProfile.hasGui
    && lib.meta.availableOn pkgs.stdenv.hostPlatform pkgs.slack) {
    home.packages = [
      pkgs.slack
    ];
  };
}
