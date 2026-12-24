# nix build .#checks.<system>.mail-triage
{ pkgs }:
let
  inherit (pkgs.callPackage ./package.nix { }) python jevServer;
in
pkgs.runCommand "mail-triage-tests" { nativeBuildInputs = [ python ]; } ''
  if ! python3 -I ${./test.py} ${./mail_triage.py} ${jevServer} >log 2>&1; then
    cat log
    exit 1
  fi
  cat log
  cp log $out
''
