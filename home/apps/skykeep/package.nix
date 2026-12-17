{
  pkgs,
  photos ? false,
}:
let
  inherit (pkgs) lib;
  version = "0.2.1";
  src = pkgs.fetchFromGitHub {
    owner = "YashwanthKamireddi";
    repo = "Skykeep";
    tag = "v${version}";
    hash = "sha256-o7xIoAa2eiDwTDlgkZg9xNsoh52yWBx2azxIvdEP4L4=";
  };
in
pkgs.rustPlatform.buildRustPackage {
  pname = "skykeep";
  inherit version src;
  cargoHash = "sha256-tTu75LzKeiJnxAiq16HxgQ21otkBP0YsuTs/0LHqh1Q=";
  npmDeps = pkgs.fetchNpmDeps {
    inherit src;
    hash = "sha256-cjlpqQc8PcIx326NmTdlEbeTm4WOd+I/9/VZpQVlfXE=";
  };

  nativeBuildInputs = with pkgs; [
    pkg-config
    nodejs
    npmHooks.npmConfigHook
    rustPlatform.bindgenHook
    wrapGAppsHook3
    desktop-file-utils
  ];
  buildInputs = with pkgs; [
    gtk3
    webkitgtk_4_1
    dbus
    sqlite
    libsecret
    libheif
    gst_all_1.gstreamer
    gst_all_1.gst-plugins-base
    gst_all_1.gst-plugins-good
    gst_all_1.gst-libav
  ];

  # The FUSE folders already require an explicit opt-in. The Photos index
  # doesn't: both periodic and push refreshes run the whole CloudKit feed.
  postPatch = lib.optionalString (!photos) ''
    substituteInPlace src-tauri/src/refresh.rs \
      --replace-fail '("photos", CLOUDKIT),' "" \
      --replace-fail 'services.contains(&service);' 'service != "photos" && services.contains(&service);'
    sed -i '/^\[Desktop Action photos\]/,$d; s/;photos;/;/' packaging/*.desktop.in
    rm packaging/apps/*.Photos.desktop
  '';

  preBuild = "npm run build";
  cargoBuildFlags = [
    "-p"
    "quince-app"
  ];
  # Avoid applying whole-program LTO to the entire Tauri/WebKit client.
  env.CARGO_PROFILE_RELEASE_LTO = "false";
  env.CARGO_PROFILE_RELEASE_CODEGEN_UNITS = "16";
  doCheck = false;

  installPhase = ''
    runHook preInstall
    make -C packaging/linux install PREFIX="$out" BIN="$(echo target/*/release/quince-app)"
    substituteInPlace "$out"/share/applications/*.desktop \
      --replace-fail 'Exec=skykeep' "Exec=$out/bin/skykeep"
    substituteInPlace "$out"/share/dbus-1/services/*.service \
      --replace-fail /usr/bin/skykeep "$out/bin/skykeep"
    desktop-file-validate "$out"/share/applications/*.desktop
    runHook postInstall
  '';

  meta = {
    description = "Native iCloud apps and CLI";
    homepage = "https://github.com/YashwanthKamireddi/Skykeep";
    license = lib.licenses.gpl3Only;
    platforms = lib.platforms.linux;
    mainProgram = "skykeep";
  };
}
