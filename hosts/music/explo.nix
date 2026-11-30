# Explo makes discovery playlists from ListenBrainz: it asks slskd's
# controller for the songs it lacks, then makes the playlist in Navidrome
# from what the library has. It runs as a container, since nixpkgs has no
# Explo, on the host's network so it reaches Navidrome on loopback.
#
# Its settings are one file from SOPS (explo/env), mounted as Explo's .env
# and also given to it as its environment for the UI_USERNAME and
# UI_PASSWORD of its web UI. The file is read-only, so settings changed in
# the web UI don't last; change them in SOPS. The file holds the Navidrome
# login and the slskd API key. What goes in it is in Justin's vault,
# 02. Areas/Homelab/Services/Explo.md, and SYSTEM_URL must be
# http://127.0.0.1:4533 here.
#
# Its HTTP_RECEIVER is the Kuma push monitor `JOB / explo`
# (intake.lab118.xyz): Explo posts to it on every run, so a night without a
# run turns the monitor down. Its web UI isn't checked; a run that never
# happens is what went unnoticed before.
#
# Its schedules are the per-playlist ones in that file, which pass
# --playlist. CRON_SCHEDULE mustn't be set: on v1.2.0 its job runs without
# --playlist, tries to start a second web UI and stops (Explo issue #176).
#
# Songs Explo fetches reach the library only after music-ingest has filed
# them, so a playlist made right after the downloads holds only what the
# library already had. music-ingest asks for explo-rebuild after it files
# songs Explo fetched, which remakes the playlists from the library with
# --download-mode skip.
{ config, pkgs, ... }:
let
  envFile = config.sops.secrets."explo/env".path;
  playlists = [ "weekly-exploration" "weekly-jams" "daily-jams" ];
  request = "/var/lib/music-ingest/explo-rebuild.request";
in
{
  # A changed env file restarts the container, so new settings take effect.
  sops.secrets."explo/env".restartUnits = [ "podman-explo.service" ];

  virtualisation.podman.enable = true;
  # Containers on podman's bridge would need its DNS on port 53 there.
  # Explo is on the host's network, so that opening stays shut.
  virtualisation.podman.dns.openFirewall = false;
  virtualisation.oci-containers.backend = "podman";
  virtualisation.oci-containers.containers.explo = {
    image = "ghcr.io/lumepart/explo:v1.2.0";
    environment = {
      # The time zone ListenBrainz is set to; the schedules run in it.
      TZ = "America/Indiana/Indianapolis";
      WEB_UI = "true";
    };
    environmentFiles = [ envFile ];
    volumes = [
      "${envFile}:/opt/explo/.env:ro"
      # Explo checks the library through Navidrome. It never needs to
      # write here, since downloads reach the library through music-ingest.
      "/music:/data:ro"
    ];
    # Its web UI listens on 7288 (facts.exploPort); the firewall keeps it
    # to loopback, and nginx serves it as explo.lab118.xyz.
    extraOptions = [ "--network=host" ];
  };

  systemd.services.podman-explo.unitConfig.RequiresMountsFor = [ "/music" ];

  # Remakes Explo's playlists from the library, without downloading.
  # music-ingest writes the request file after it files songs Explo fetched.
  systemd.services.explo-rebuild = {
    description = "Remake Explo's playlists from what the library has";
    after = [ "podman-explo.service" ];
    requires = [ "podman-explo.service" ];
    serviceConfig.Type = "oneshot";
    script = ''
      rm -f ${request}
      for playlist in ${toString playlists}; do
        ${pkgs.podman}/bin/podman exec explo sh -c \
          "cd /opt/explo && ./explo --config /opt/explo/.env --playlist $playlist --download-mode skip" \
          || echo "explo-rebuild: $playlist failed"
      done
    '';
  };

  systemd.paths.explo-rebuild = {
    wantedBy = [ "multi-user.target" ];
    pathConfig.PathExists = request;
  };
}
