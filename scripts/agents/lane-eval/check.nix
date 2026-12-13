# nix build .#checks.<system>.lane-eval
{ pkgs }:
pkgs.runCommand "lane-eval-tests"
  {
    nativeBuildInputs = [ pkgs.python3 pkgs.nodejs ];
  }
  ''
    cp -r ${./.} lane-eval
    chmod -R u+w lane-eval
    export HOME=$TMPDIR
    if ! python3 -I lane-eval/test.py ${../routing.json} >log 2>&1; then
      cat log
      exit 1
    fi
    cat log
    cp log $out
  ''
