# Asahi stuff that works but isn't settled yet. All off by default.
{ config, lib, ... }:
let
  cfg = config.macbook.experimental;
  builtIn = lib.findFirst (d: d.name == "built-in") (throw "no built-in display")
    config.systemProfile.displays;
in
{
  options.macbook.experimental = {
    notch = lib.mkEnableOption "the screen rows beside the notch, with the bar beside it";
    allCodecs = lib.mkEnableOption "H.264 and HEVC hardware decoding, not just VP9";
    vaapi = lib.mkEnableOption "VA-API for the video decoder, so Zen and mpv can use it";
  };

  config = lib.mkMerge [
    (lib.mkIf cfg.notch {
      boot.kernelParams = [ "appledrm.show_notch=1" ];
      home-manager.users.${config.systemProfile.username}.wayle.notchedOutput = builtIn.output;
    })
    (lib.mkIf cfg.allCodecs {
      hardware.asahi.avd.codecs = [ "all" ];
    })
    (lib.mkIf cfg.vaapi {
      hardware.asahi.avd.vaapi-support = true;
    })
  ];

  # Not in Asahi yet (as of 2026-12): VRR, Touch ID, HDR, and DisplayPort
  # over USB-C (only in the fairydust branch). The HDMI port works.
}
