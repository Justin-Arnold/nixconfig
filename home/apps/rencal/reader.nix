{ inputs, pkgs }:
let
  caldir = inputs.caldir.packages.${pkgs.stdenv.hostPlatform.system}.caldir;
  flags = [ "-p" "caldir-core" "--bin" "wayle-events" ];
in
# Compile the small reader against the same core and lockfile as the provider.
# No second copy of Caldir's event/recurrence or authentication logic.
pkgs.rustPlatform.buildRustPackage {
  pname = "wayle-events";
  inherit (caldir) version src;
  cargoLock.lockFile = "${inputs.caldir}/Cargo.lock";
  postPatch = ''
    mkdir -p caldir-core/src/bin
    cp ${./events.rs} caldir-core/src/bin/wayle-events.rs
  '';
  cargoBuildFlags = flags;
  cargoTestFlags = flags;
  nativeBuildInputs = [ pkgs.makeWrapper ];
  postFixup = ''
    wrapProgram "$out/bin/wayle-events" --set PATH ${caldir}/bin
  '';
}
