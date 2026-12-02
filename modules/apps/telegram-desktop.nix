# Telegram Desktop. Telegram is where the lab's agents reach Justin: the
# board's questions from board-bridge, and the concierge on openclaw.
{ pkgs, lib, config, ... }:

let cfg = config.modules.apps.telegram-desktop;
in {
  options.modules.apps.telegram-desktop = {
    enable = lib.mkEnableOption "Telegram Desktop";
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ pkgs.telegram-desktop ];
  };
}
