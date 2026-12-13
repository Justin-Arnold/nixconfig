# Phyle, Justin's dual-pane file manager (github.com/Justin-Arnold/phyle),
# built from source by its own flake, the `phyle` input. It moves with
# flake.lock: `nix flake update phyle` picks up new commits.
#
# Its saved connections and settings are in ~/.local/share/xyz.lab118.phyle,
# and connection passwords in the Secret Service (gnome-keyring here).
{ pkgs, lib, config, inputs, ... }:

let cfg = config.modules.apps.phyle;
in {
  options.modules.apps.phyle = {
    enable = lib.mkEnableOption "Phyle, the dual-pane file manager";
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [
      inputs.phyle.packages.${pkgs.stdenv.hostPlatform.system}.default
    ];
    # Phyle's Network section finds servers by mDNS, and the firewall drops the replies without this
    networking.firewall.allowedUDPPorts = [ 5353 ];
    # Folders open in Phyle. VS Code claims them too, so name it. "Show in
    # folder" needs nothing here: Phyle's D-Bus service comes with the package.
    xdg.mime.defaultApplications."inode/directory" = "Phyle.desktop";
  };
}
