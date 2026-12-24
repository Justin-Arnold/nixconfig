# My mail client on the Linux machines. Canary has no Linux build.
{ lib, pkgs, osConfig, ... }:
let
  inherit (osConfig.systemProfile) palette theme;

  mailspring = import ./mailspring.nix {
    inherit lib pkgs;
    # Electron only finds the keyring on desktops it knows, and Hyprland isn't one
    commandLineArgs = "--password-store=gnome-libsecret";
  };

  # The theme's folder in Mailspring's packages. The name stays the same for
  # every theme, so Mailspring keeps it picked when systemProfile.theme changes.
  themeName = "ui-system-profile";
  themeDir = "Mailspring/packages/${themeName}";

  # A template with each {{role}} filled in from the palette.
  render = name: text:
    let
      rendered = lib.replaceStrings
        (map (role: "{{${role}}}") (lib.attrNames palette))
        (lib.attrValues palette)
        text;
    in
    assert lib.assertMsg (!lib.hasInfix "{{" rendered)
      "mailspring: ${name} names a color that isn't one of the palette's roles";
    rendered;
in
{
  home.packages = [ mailspring ];

  # The theme, listed in Preferences > Appearance by the theme's name, such as
  # "Gneiss". Pick it there once: Mailspring saves it in config.json, with the
  # accounts, so it can't be set from here.
  xdg.configFile = {
    "${themeDir}/package.json".text = builtins.toJSON {
      name = themeName;
      displayName = lib.concatMapStringsSep " " lib.toSentenceCase (lib.splitString "-" theme);
      description = "Mailspring's Dark theme in the system profile's colors";
      theme = "ui";
      version = "0.1.0";
      engines.mailspring = "*";
      private = true;
    };
    "${themeDir}/styles/ui-variables.less".text =
      render "ui-variables.less" (builtins.readFile ./theme/ui-variables.less);
  };
}
