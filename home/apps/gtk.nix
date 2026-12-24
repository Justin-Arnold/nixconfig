# GTK in the theme's colors. adw-gtk3 is libadwaita's look for GTK 3 and reads
# the same color names, so GTK 3 and 4 both get them from the table below.
# Electron apps draw their right-click menus from the GTK 3 colors too.
{ lib, pkgs, osConfig, ... }:
let
  inherit (osConfig.systemProfile) palette;

  # libadwaita's color names, minus "-color", and the palette role for each.
  # Cards and shades keep libadwaita's see-through defaults, so a card still
  # shows on a dialog or sidebar.
  colors = {
    window-bg = "bg";
    window-fg = "fg";
    view-bg = "bg";
    view-fg = "fg";
    headerbar-bg = "bg-subtle";
    headerbar-fg = "fg";
    headerbar-border = "fg";
    sidebar-bg = "bg-subtle";
    sidebar-fg = "fg";
    sidebar-backdrop = "bg-subtle";
    secondary-sidebar-bg = "bg-subtle";
    secondary-sidebar-fg = "fg";
    secondary-sidebar-backdrop = "bg-subtle";
    card-fg = "fg";
    dialog-bg = "overlay";
    dialog-fg = "fg";
    popover-bg = "overlay";
    popover-fg = "fg";
    thumbnail-bg = "elevated";
    thumbnail-fg = "fg";

    accent = "accent";
    accent-bg = "accent";
    accent-fg = "on-accent";
    destructive = "red";
    destructive-bg = "red";
    destructive-fg = "on-accent";
    success = "green";
    success-bg = "green";
    success-fg = "on-accent";
    warning = "yellow";
    warning-bg = "yellow";
    warning-fg = "on-accent";
    error = "red";
    error-bg = "red";
    error-fg = "on-accent";
  };

  # GTK 3 takes them as named colors, libadwaita as CSS variables
  gtk3Css = lib.concatStrings (lib.mapAttrsToList
    (name: role: "@define-color ${lib.replaceStrings [ "-" ] [ "_" ] name}_color ${palette.${role}};\n")
    colors);
  gtk4Css = ":root {\n"
    + lib.concatStrings (lib.mapAttrsToList (name: role: "  --${name}-color: ${palette.${role}};\n") colors)
    + "}\n";
in
{
  gtk = {
    enable = true;
    theme = {
      name = "adw-gtk3-dark";
      package = pkgs.adw-gtk3;
    };
    # adw-gtk3 has no GTK 2 theme
    gtk2.theme = {
      name = "Adwaita-dark";
      package = pkgs.gnome-themes-extra;
    };
    gtk3.extraConfig.gtk-application-prefer-dark-theme = 1;
    gtk4.extraConfig.gtk-application-prefer-dark-theme = 1;
    gtk3.extraCss = gtk3Css;
    gtk4.extraCss = gtk4Css;
  };

  dconf.settings."org/gnome/desktop/interface".color-scheme = "prefer-dark";
}
