# Asahi support from nixos-apple-silicon. Mostly left on its defaults.
{ inputs, ... }:
{
  imports = [ inputs.nixos-apple-silicon.nixosModules.apple-silicon-support ];

  # Has to be set explicitly now, the default is going to false
  hardware.asahi.enable = true;

  # Firmware loads from /boot/vendorfw at boot. If wifi or bluetooth go
  # missing, rebuild it from macOS: curl https://alx.sh | sh, then
  # "Rebuild vendor firmware package".

  # Don't touch the PipeWire/WirePlumber config or ALSA_CONFIG_UCM2. Asahi's
  # audio setup and speakersafetyd are what keep the speakers from blowing.

  # Don't set boot.kernelPackages, the module brings its own kernel.

  # Don't turn on system.etc.overlay, switching breaks on 16K pages:
  # https://github.com/nix-community/nixos-apple-silicon/issues/600
}
