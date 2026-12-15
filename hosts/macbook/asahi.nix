# Asahi support from nixos-apple-silicon. Mostly left on its defaults.
{ inputs, ... }:
{
  imports = [ inputs.nixos-apple-silicon.nixosModules.apple-silicon-support ];

  # Has to be set explicitly now, the default is going to false
  hardware.asahi.enable = true;

  # Firmware loads from /boot/vendorfw at boot. If wifi or bluetooth go
  # missing, rebuild it from macOS: curl https://alx.sh | sh, then
  # "Rebuild vendor firmware package".

  # Keep Asahi's speaker protection, routing and ALSA_CONFIG_UCM2 intact.
  # Pausing or seeking can pop when the J316 speaker filter goes idle.
  # https://github.com/AsahiLinux/asahi-audio/issues/84
  nixpkgs.overlays = [
    (_final: prev: {
      asahi-audio = prev.asahi-audio.overrideAttrs (old: {
        postInstall = (old.postInstall or "") + ''
          graph="$out/share/asahi-audio/j316/graph.json"
          for side in capture playback; do
            header="\"$side.props\": {"
            substituteInPlace "$graph" --replace-fail "$header" "$header"'
                  "node.pause-on-idle": "false",
                  "session.suspend-timeout-seconds": 0,'
          done
        '';
      });
    })
  ];

  # Don't set boot.kernelPackages, the module brings its own kernel.

  # Don't turn on system.etc.overlay, switching breaks on 16K pages:
  # https://github.com/nix-community/nixos-apple-silicon/issues/600
}
