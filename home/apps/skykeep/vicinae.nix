{
  pkgs,
  skykeep,
  notes,
  reminders,
}:
let
  inherit (pkgs) lib;
  commands =
    lib.optional notes {
      name = "notes";
      title = "Search Apple Notes";
      description = "Find words in synced iCloud notes";
      icon = "Notes.png";
      mode = "view";
    }
    ++ lib.optional reminders {
      name = "reminders";
      title = "Search Apple Reminders";
      description = "Find unfinished reminders across lists or add a reminder";
      icon = "Reminders.png";
      mode = "view";
    };
  manifest = pkgs.writeText "package.json" (
    builtins.toJSON {
      name = "skykeep";
      title = "Skykeep";
      author = "nixconfig";
      description = "Search the local iCloud library";
      icon = (builtins.head commands).icon;
      inherit commands;
    }
  );
in
# Vicinae supplies React and its API. Use its esbuild settings without
# fetching another copy of either dependency.
pkgs.runCommand "skykeep" { nativeBuildInputs = [ pkgs.esbuild ]; } ''
  mkdir -p "$out/assets"
  cp ${manifest} "$out/package.json"
  icons=${skykeep}/share/icons/hicolor/128x128/apps/io.github.yashwanthkamireddi.Skykeep
  ${lib.concatMapStrings (cmd: ''
    cp "$icons.${cmd.icon}" "$out/assets/${cmd.icon}"
    esbuild ${./search.jsx} --bundle --format=cjs --platform=node --jsx=automatic \
      --external:react --external:@vicinae/api \
      --define:NOTES=${lib.boolToString (cmd.name == "notes")} \
      --define:SKYKEEP='"${lib.getExe skykeep}"' \
      --define:BUSCTL='"${pkgs.systemd}/bin/busctl"' \
      --outfile="$out/${cmd.name}.js"
  '') commands}
''
