# Jellyfin, with its transcoding on the passed-through iGPU.
#
# The VM normally runs on proxmox10 with an Iris Xe (Raptor Lake, Gen12),
# and fails over to a mini PC with a UHD 630 (Coffee Lake, Gen9.5). Both
# drive the same way, so nothing changes after a failover:
# - VA-API through Intel's iHD driver, not QSV, which on the UHD 630 would
#   need Intel's old Media SDK (marked insecure in nixpkgs);
# - HDR tone mapping on OpenCL. In the 2026-11-30 passthrough test, VPP tone
#   mapping came out far too dark, and OpenCL's looked right.
# The codec lists are what both GPUs can do. AV1 decoding stays off, since
# the UHD 630 can't, and Jellyfin doesn't fall back to the CPU when the GPU
# refuses.
#
# Jellyfin's libraries, users and playback history live in its own data
# folder, made in its first-run wizard; the transcoding settings are written
# from here on every start (forceEncodingConfig).
{ config, lib, pkgs, ... }:
let
  facts = import ./facts.nix;
  renderNode = "/dev/dri/renderD128";

  # Intel's OpenCL runtime comes in two lines: the current one for Gen12
  # (Iris Xe) and "legacy1" for Gen8-11 (UHD 630). Both name their loader
  # file intel-neo.icd, so they can't share /run/opengl-driver. Jellyfin gets
  # its own folder with both under different names; on each GPU only one of
  # them finds a device.
  openclVendors = pkgs.runCommand "jellyfin-opencl-vendors" { } ''
    mkdir -p $out
    cp ${pkgs.intel-compute-runtime}/etc/OpenCL/vendors/intel-neo.icd $out/intel-neo.icd
    cp ${pkgs.intel-compute-runtime-legacy1}/etc/OpenCL/vendors/intel-neo.icd $out/intel-neo-legacy1.icd
  '';
in
{
  # The GuC, HuC and DMC firmware the i915 driver loads for both GPUs.
  hardware.enableRedistributableFirmware = true;

  hardware.graphics = {
    enable = true;
    # VA-API for both GPUs. The current OpenCL runtime is also here, for
    # clinfo at the shell; Jellyfin uses openclVendors above.
    extraPackages = [ pkgs.intel-media-driver pkgs.intel-compute-runtime ];
  };

  environment.systemPackages = [ pkgs.libva-utils pkgs.clinfo ];

  services.jellyfin = {
    enable = true;

    hardwareAcceleration = {
      enable = true;
      type = "vaapi";
      device = renderNode;
    };

    # The settings below replace encoding.xml at every start, so a change made
    # in the dashboard lasts only until then. Make it here instead.
    forceEncodingConfig = true;
    transcoding = {
      # A full 4K transcode can fill the root disk. Pause ffmpeg when it
      # gets ahead of the player and discard older HLS segments as it goes.
      throttleTranscoding = true;
      deleteSegments = true;
      enableHardwareEncoding = true;
      # Tone mapping without VPP is Jellyfin's OpenCL path.
      enableToneMapping = true;
      hardwareDecodingCodecs = {
        h264 = true;
        hevc = true;
        hevc10bit = true;
        mpeg2 = true;
        vc1 = true;
        vp8 = true;
        vp9 = true;
      };
      # Both GPUs encode HEVC; neither encodes AV1. H.264 is always on.
      hardwareEncodingCodecs.hevc = true;
    };
  };

  users.users.jellyfin.extraGroups = [ "render" "video" ];

  systemd.services.jellyfin = {
    # The pinned NixOS module declares deleteSegments but leaves it out of
    # encoding.xml. Set it after the module writes the file, even when its
    # pre-start script exits early because the file already matches.
    serviceConfig.ExecStartPre = lib.mkAfter [
      (let
        cfg = config.services.jellyfin;
      in
        "${lib.getExe pkgs.xmlstarlet} ed --inplace"
        + " -d /EncodingOptions/EnableSegmentDeletion"
        + " -s /EncodingOptions -t elem -n EnableSegmentDeletion -v ${lib.boolToString cfg.transcoding.deleteSegments}"
        + " ${cfg.configDir}/encoding.xml")
    ];
    environment = {
      LIBVA_DRIVER_NAME = "iHD";
      OCL_ICD_VENDORS = "${openclVendors}";
    };
    # No films without the NAS (./media.nix).
    unitConfig.RequiresMountsFor = [ "/media" ];
  };

  assertions = [
    {
      assertion = config.services.jellyfin.transcoding.hardwareDecodingCodecs.av1 == false
        && config.services.jellyfin.transcoding.hardwareDecodingCodecs.hevcRExt10bit == false
        && config.services.jellyfin.transcoding.hardwareDecodingCodecs.hevcRExt12bit == false;
      message = "jellyfin: hardware decoding is limited to what the UHD 630 fallback can do too (no AV1, no HEVC RExt).";
    }
  ];
}
