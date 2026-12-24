# mail-triage: Jev sorts my Gmail, and nothing moves until I run act.
# Both secrets have to be in secrets.yaml before the first switch with this,
# or sops-nix fails and the desktop gets none of its secrets. How to make
# them is in the vault's desktop note.
{ config, lib, pkgs, ... }:
let
  mailTriage = pkgs.callPackage ./package.nix { };
  secret = name: config.sops.secrets.${name}.path;
in
{
  sops.secrets = {
    "jev/mail-triage-key".sopsFile = ../../../secrets/secrets.yaml;
    "google/mail-triage-oauth-client".sopsFile = ../../../secrets/secrets.yaml;
  };

  home.packages = [
    (pkgs.writeShellApplication {
      name = "mail-triage";
      text = ''
        state="''${XDG_STATE_HOME:-$HOME/.local/state}/mail-triage"
        export MAIL_TRIAGE_STATE="$state"
        export MAIL_TRIAGE_CLIENT=${secret "google/mail-triage-oauth-client"}
        export JEV_CALL_LOG="$state/jev.log"
        JEV_API_KEY="$(< ${secret "jev/mail-triage-key"})"
        export JEV_API_KEY
        exec ${lib.getExe mailTriage} "$@"
      '';
    })
  ];
}
