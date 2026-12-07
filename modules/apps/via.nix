# VIA, the keyboard configurator for keyboards whose firmware has VIA turned
# on: remap keys, layers and macros, saved on the keyboard itself. It talks to
# the keyboard over hidraw, which only root can open by default.
#
# The udev rule nixpkgs ships with VIA makes every hidraw device world
# read-write (MODE 0666), keyboards and security keys included. This rule
# instead gives hidraw to whoever is logged in at the seat. "uaccess" only
# works in rules read before systemd's 73-seat-late.rules, and
# services.udev.extraRules lands in 99-local.rules, so the rule goes in a
# package of its own with an early name.
{ pkgs, lib, config, ... }:

let
  cfg = config.modules.apps.via;

  udevRules = pkgs.writeTextFile {
    name = "via-udev-rules";
    destination = "/etc/udev/rules.d/70-via.rules";
    text = ''
      KERNEL=="hidraw*", SUBSYSTEM=="hidraw", TAG+="uaccess"
    '';
  };
in {
  options.modules.apps.via = {
    enable = lib.mkEnableOption "VIA, the keyboard configurator";
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ pkgs.via ];
    services.udev.packages = [ udevRules ];
  };
}
