# nix build .#checks.<system>.lists-gateway
{ pkgs }:
pkgs.runCommand "lists-gateway-tests" { nativeBuildInputs = [ pkgs.python3 ]; } ''
  if ! python3 -I ${./test.py} ${./gateway.py} >log 2>&1; then
    cat log
    exit 1
  fi
  cat log
  cp log $out
''
