# nix build .#checks.<system>.lists-gateway
# The gateway against a fake vault, then Home Assistant's package against the
# gateway's operations (home-assistant/test.py).
{ pkgs }:
let
  python = pkgs.python3.withPackages (p: [ p.pyyaml ]);
  ha = ./home-assistant;
in
pkgs.runCommand "lists-gateway-tests" { nativeBuildInputs = [ python ]; } ''
  status=0
  python3 -I ${./test.py} ${./gateway.py} >log 2>&1 || status=1
  python3 -I ${ha}/test.py ${./gateway.py} ${ha}/lists.yaml ${ha}/sentences.yaml ${ha}/instructions.md >>log 2>&1 \
    || status=1
  cat log
  [ $status -eq 0 ] || exit 1
  cp log $out
''
