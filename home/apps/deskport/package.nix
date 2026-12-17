{ inputs, pkgs }:
let
  upstream = inputs.deskport.packages.${pkgs.stdenv.hostPlatform.system}.deskport;
in
upstream.overrideAttrs (old: {
  # Removing Sunshine alone breaks pairing: the normal GUI expects a
  # host identity and listens for mutual binding. Use the outbound role.
  postPatch = (old.postPatch or "") + ''
    substituteInPlace moonlight-qt.pro \
      --replace-fail 'SUBDIRS += host/linux/seamless' "" \
      --replace-fail 'SUBDIRS += host/linux' ""
    # Apply the existing guard against the host/setup CLI in every profile.
    substituteInPlace app/main.cpp \
      --replace-fail 'if (!inputTestProfile.isEmpty() &&' 'if (' \
      --replace-fail 'Input test profiles are client-only' 'This DeskPort build is client-only' \
      --replace-fail 'inputTestProfile.isEmpty() ? PeerManager::Mode::PlatformDefault : PeerManager::Mode::ClientOnly' \
                     'PeerManager::Mode::ClientOnly'

    # Give Hyprland the shortcut. A second launch normally brings up the
    # device list, even while connected. Use the native hide/recall path.
    substituteInPlace app/appbootstrap.cpp \
      --replace-fail 'instance.activate = showDevices;' \
                     'instance.activate = [toggleWindow] { toggleWindow(false, {}); };'
  '';

  # Upstream's install hooks add the host and its KWin permissions.
  postInstall = "";
  postFixup = "";
  passthru = removeAttrs old.passthru [ "sessionHost" ];
})
