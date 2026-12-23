# Lock screen, in the theme's colors
{ lib, osConfig, ... }:
let
  inherit (osConfig.systemProfile) palette;
  font = osConfig.systemProfile.fonts.primary.family;
  fingerprint = osConfig.security.pam.services.hyprlock.fprintAuth;
  # hyprlock wants rgb(rrggbb)
  rgb = role: "rgb(${lib.removePrefix "#" palette.${role}})";
in
{
  config = lib.mkIf osConfig.systemProfile.hasGui {
    programs.hyprlock = {
      enable = true;
      settings = {
        general = {
          hide_cursor = true;
          ignore_empty_input = !fingerprint;
        };

        background = [
          {
            monitor = "";
            color = rgb "bg";
          }
        ];

        label = [
          {
            monitor = "";
            text = "$TIME";
            color = rgb "fg";
            font_family = font;
            font_size = 96;
            position = "0, 160";
            halign = "center";
            valign = "center";
          }
        ];

        input-field = [
          {
            monitor = "";
            size = "320, 56";
            position = "0, -40";
            halign = "center";
            valign = "center";
            outline_thickness = 2;
            rounding = 10;
            font_family = font;
            outer_color = rgb "border";
            inner_color = rgb "surface";
            font_color = rgb "fg";
            check_color = rgb "accent";
            fail_color = rgb "red";
            placeholder_text = if fingerprint then "Password or Enter to scan" else "Password";
            fade_on_empty = false;
          }
        ];
      };
    };
  };
}
