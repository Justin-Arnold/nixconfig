# nix build .#checks.<system>.browser-tools
#
# site-check and page-film in a real Chromium, on a site with a planted
# mistake of each kind and one without.
{ pkgs }:
let
  scripts = import ../scripts.nix { inherit pkgs; };
in
pkgs.runCommand "browser-tools-tests"
  {
    nativeBuildInputs = [ pkgs.python3 ];
    # The sandbox has no fonts, and text without one has no size, so axe
    # and the copy check would see nothing.
    FONTCONFIG_FILE = pkgs.makeFontsConf { fontDirectories = [ pkgs.dejavu_fonts ]; };
  }
  ''
    export HOME=$TMPDIR
    if ! python3 -I ${./browser-tools-test.py} ${scripts.siteCheck}/bin/site-check ${scripts.pageFilm}/bin/page-film >log 2>&1; then
      cat log
      exit 1
    fi
    cat log
    cp log $out
  ''
