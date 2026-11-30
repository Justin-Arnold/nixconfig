# nix build .#checks.<system>.music-ingest
#
# test.py: music_ingest.py's planning and routing, and qualitywins' rules.
# pipeline-test.sh: beets' real import pipeline with the plugin, offline, on
# tracks ffmpeg generates: upgrades keep the old copy, a single already on
# an album is skipped, an album takes a single's place, a worse copy stays
# out. It fails if a beets update changes what the plugin hooks into.
{ pkgs }:
let
  python = pkgs.python3.withPackages (ps: [ ps.beets ]);
in
pkgs.runCommand "music-ingest-tests"
  {
    nativeBuildInputs = [ python pkgs.ffmpeg ];
  }
  ''
    export HOME=$TMPDIR
    if ! python3 -I ${./test.py} ${./music_ingest.py} ${./qualitywins.py} >log 2>&1; then
      cat log
      exit 1
    fi
    if ! sh ${./pipeline-test.sh} ${./qualitywins.py} >>log 2>&1; then
      cat log
      exit 1
    fi
    cat log
    cp log $out
  ''
