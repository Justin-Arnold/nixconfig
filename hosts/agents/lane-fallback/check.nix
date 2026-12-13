# nix build .#checks.<system>.lane-fallback
{ pkgs }:
pkgs.runCommand "lane-fallback-tests"
  {
    nativeBuildInputs = [ pkgs.python3 ];
  }
  ''
    if ! python3 -I ${./test.py} ${./lane-fallback.py} >log 2>&1; then
      cat log
      exit 1
    fi
    cat log
    cp log $out
  ''
