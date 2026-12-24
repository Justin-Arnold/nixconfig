# Mailspring compiles its stylesheets with the theme's variables when it
# starts, and a theme that won't compile isn't used. check.js does the same,
# through Mailspring's own less-cache: the theme's stylesheets, then every
# one of Mailspring's.
#
# A stylesheet can also compile and still lose the theme's colors, if the
# theme's imports change which copy of Mailspring's defaults LESS keeps. So
# each one is also compiled with the theme flattened the way Mailspring's own
# themes are written, Dark's file followed by the theme's colors, and the two
# must come out the same.
#
# files: the theme's files by their path in its folder, as text.
{ pkgs, lib, files }:
let
  mailspring = import ./mailspring.nix { inherit lib pkgs; };
  app = "${mailspring.src}/app";
in
pkgs.runCommand "mailspring-theme-check" { nativeBuildInputs = [ pkgs.nodejs ]; } ''
  ${lib.concatStrings (lib.mapAttrsToList (path: text: ''
    install -Dm644 ${pkgs.writeText (baseNameOf path) text} theme/${path}
  '') files)}

  # The fields Mailspring needs to list it as a theme
  node -e '
    const p = require(process.argv[1]);
    if (!/^[a-zA-Z0-9._-]+$/.test(p.name) || p.theme !== "ui" || !p.engines?.mailspring) {
      console.error("package.json is missing a name, theme or engines.mailspring");
      process.exit(1);
    }
  ' "$PWD/theme/package.json"

  mkdir -p flat/styles
  {
    cat ${app}/internal_packages/ui-dark/styles/ui-variables.less
    grep -v '^@import' theme/styles/ui-variables.less
  } > flat/styles/ui-variables.less

  node ${./check.js} ${mailspring.mailspring-app}/node_modules/less-cache \
    ${app} "$PWD/theme" "$PWD/flat" "$PWD/cache"
  touch "$out"
''
