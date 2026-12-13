{ pkgs, lib, osConfig, ... }:

{
  home.packages = lib.mkIf (!osConfig.systemProfile.isServer) [
    pkgs.pnpm
  ];
}
