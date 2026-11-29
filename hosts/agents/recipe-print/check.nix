# nix build .#checks.<system>.recipe-print
# The page print.py lays out, the PDF WeasyPrint renders from it, and the
# service as systemd starts it, with a stand-in for lp.
{ pkgs }:
let
  python = pkgs.python3.withPackages (p: [ p.weasyprint ]);
  fonts = pkgs.makeFontsConf { fontDirectories = [ pkgs.atkinson-hyperlegible pkgs.dejavu_fonts ]; };
in
pkgs.runCommand "recipe-print-tests" { nativeBuildInputs = [ python pkgs.poppler-utils ]; } ''
  export HOME=$TMPDIR XDG_CACHE_HOME=$TMPDIR/cache FONTCONFIG_FILE=${fonts}
  status=0
  python3 -I ${./test.py} ${./.}/print.py >log 2>&1 || status=1
  cat log
  [ $status -eq 0 ] || exit 1
  cp log $out
''
