# music-ingest: what slskd downloads gets tagged, sorted, deduplicated and
# filed into the library by beets. See music-ingest/music_ingest.py for a
# run step by step, and music-ingest/qualitywins.py for the duplicate rules.
#
# - Matched songs go into /music, named like the rest of the library:
#   Artist/Album/NN. Title, and singles in Artist/Singles/Title.
# - Everything else goes to Media/music-review on the NAS, and nothing is
#   deleted:
#     unmatched/   beets couldn't match it to MusicBrainz with confidence
#     skipped/     a copy no better than the one the library has
#     replaced/    the library's old copy, after a better one came in. A
#                  reimport of the library copies every file it retags here
#                  too.
#     corrupt/     the file doesn't decode
#     extras/      non-audio files that came with an album
#   A folder there stays only while it holds something, so what's there is
#   what waits for review. Each run's report stays on this host, in
#   /var/lib/music-ingest/runs/<run>/report.json, for 30 days.
# - Downloads that aren't music go to Media/Unsorted.
#
# Run beets by hand with `music-beet` (as root): it takes the same lock and
# config as the service. That config imports quietly and never prompts, so
# to file something from music-review, give beets its MusicBrainz ID:
# `music-beet import -s -S <recording ID> <file>`.
#
# Its secrets, all in secrets/hosts/music.yaml:
#   music-ingest/kuma-push-url    the Kuma push monitor for the runs
#   music-ingest/navidrome-login  "user:password" of a Navidrome admin
#                                 (startScan needs one), ideally its own
#                                 `ingest` user
#   music-ingest/alerta-key       an Alerta API key, for the weekly digest
{ config, lib, pkgs, ... }:
let
  cfg = config.music.ingest;
  facts = import ./facts.nix;
  state = "/var/lib/music-ingest";
  media = "/mnt/media";
  yaml = pkgs.formats.yaml { };

  pluginDir = pkgs.linkFarm "qualitywins" [
    { name = "qualitywins.py"; path = ./music-ingest/qualitywins.py; }
  ];

  # Explo's songs and lone files come in as singletons; their own folder in
  # the library keeps them apart from albums.
  paths = {
    default = "$albumartist/$album%aunique{}/$track. $title";
    singleton = "$artist/Singles/$title";
    comp = "Various Artists/$album%aunique{}/$track. $title";
  };

  beetsConfig = yaml.generate "beets.yaml" {
    directory = "/music";
    library = cfg.beetsLibrary;
    pluginpath = [ "${pluginDir}" ];
    plugins = [ "musicbrainz" "chroma" "fetchart" "embedart" "lastgenre" "ftintitle" "scrub" "replaygain" "qualitywins" ];
    threaded = true;
    "import" = {
      move = true;
      copy = false;
      write = true;
      quiet = true;
      # Anything without a confident match stays in the work folder, and
      # music-ingest moves it to music-review/unmatched.
      quiet_fallback = "skip";
      incremental = false;
      resume = false;
      timid = false;
      # The better copy wins, track by track (qualitywins.py).
      duplicate_action = "upgrade";
      duplicate_keys = {
        album = "qw_albumkey";
        item = "qw_itemkey";
      };
      log = "${state}/beets/import.log";
    };
    # beets docks every match by a "data source" penalty (0.5) when more than
    # one metadata source is loaded and the file has none recorded yet.
    # chroma (AcoustID) counts as a second source, so perfect matches of new
    # downloads scored 88.9% and missed the bar. Zero for MusicBrainz, which
    # is where every match comes from.
    musicbrainz.data_source_mismatch_penalty = 0;
    match = {
      # beets' default bar for quiet imports. On the first backlog
      # (2026-11-29), every real match was within it (97.8 to 100%), and
      # what fell short was rightly left for review.
      strong_rec_thresh = 0.04;
      preferred = {
        countries = [ "US" "GB|UK" "XW" ];
        media = [ "Digital Media|File" "CD" ];
        original_year = true;
      };
    };
    inherit paths;
    clutter = [ "Thumbs.DB" ".DS_Store" "*.nfo" "*.sfv" "*.m3u" "*.m3u8" "*.log" "*.cue" "*.txt" ];
    # ReplayGain tags only: players even out the loudness, and the audio
    # itself isn't changed.
    replaygain = {
      backend = "ffmpeg";
      auto = true;
      overwrite = false;
    };
    fetchart = {
      auto = true;
      minwidth = 500;
      maxwidth = 1500;
      sources = [ "filesystem" "coverart" "itunes" "amazon" "albumart" ];
    };
    embedart = {
      auto = true;
      maxwidth = 1000;
      remove_art_file = false;
    };
    lastgenre = {
      auto = true;
      count = 1;
    };
    ftintitle.auto = true;
    scrub.auto = true;
    chroma.auto = true;
    qualitywins = {
      replaced = "${media}/music-review/replaced";
      decisions = "${state}/decisions.jsonl";
    };
    ui.color = false;
  };

  # The one-time index: the library as it stands, in place. No plugins, so
  # nothing writes cover files or changes tags or genres.
  indexConfig = yaml.generate "beets-index.yaml" {
    directory = "/music";
    library = cfg.beetsLibrary;
    plugins = [ ];
    "import" = {
      move = false;
      copy = false;
      write = false;
      autotag = false;
      quiet = true;
      incremental = false;
      resume = false;
      duplicate_action = "keep";
      log = "${state}/beets/index.log";
    };
    inherit paths;
    ui.color = false;
  };

  musicBeet = pkgs.writeShellScriptBin "music-beet" ''
    export BEETSDIR=${state}/beets
    exec ${pkgs.util-linux}/bin/flock ${state}/beets/lock ${cfg.beets}/bin/beet -c ${beetsConfig} "$@"
  '';

  secret = name: config.sops.secrets."music-ingest/${name}".path;

  common = mode: {
    environment = {
      DOWNLOADS = config.services.slskd.settings.directories.downloads;
      STATE = state;
      LIBRARY = "/music";
      MEDIA = media;
      BEET = "${cfg.beets}/bin/beet";
      BEETS_CONFIG = "${beetsConfig}";
      BEETS_INDEX_CONFIG = "${indexConfig}";
      # beets makes its own config folder even when given -c, by default
      # under ~/.config, which the sandbox keeps read-only.
      BEETSDIR = "${state}/beets";
      SETTLE_MINUTES = toString cfg.settleMinutes;
      EXPLO_UNIT = "podman-explo.service";
      NAVIDROME_URL = "http://127.0.0.1:${toString facts.navidromePort}";
      ALERTA_URL = cfg.alertaUrl;
    };
    path = [ pkgs.flac pkgs.ffmpeg pkgs.systemd ];
    unitConfig.RequiresMountsFor = [ "/music" media ];
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${lib.getExe pkgs.python3} -I ${./music-ingest/music_ingest.py} ${mode}";
      StateDirectory = "music-ingest";
      LoadCredential = [
        "kuma-push-url:${secret "kuma-push-url"}"
        "navidrome-login:${secret "navidrome-login"}"
        "alerta-key:${secret "alerta-key"}"
      ];
      UMask = "0022";
      NoNewPrivileges = true;
      ProtectSystem = "strict";
      ProtectHome = true;
      ReadWritePaths = [ config.services.slskd.settings.directories.downloads media "/music" ];
      PrivateTmp = true;
      PrivateDevices = true;
      ProtectKernelTunables = true;
      ProtectKernelModules = true;
      ProtectKernelLogs = true;
      ProtectControlGroups = true;
      ProtectClock = true;
      ProtectHostname = true;
      RestrictAddressFamilies = [ "AF_INET" "AF_INET6" "AF_UNIX" ];
      RestrictNamespaces = true;
      RestrictRealtime = true;
      LockPersonality = true;
      SystemCallArchitectures = "native";
    };
  };
in
{
  options.music.ingest = {
    beets = lib.mkOption {
      type = lib.types.package;
      default = pkgs.beets;
      defaultText = lib.literalExpression "pkgs.beets";
      description = "beets, with the plugins music-ingest's config turns on.";
    };

    beetsLibrary = lib.mkOption {
      type = lib.types.str;
      default = "${state}/beets/library.db";
      description = "beets' library database, on the VM's own disk (./backup.nix backs it up).";
    };

    settleMinutes = lib.mkOption {
      type = lib.types.ints.positive;
      default = 15;
      description = "How long a download must sit unchanged before it's taken.";
    };

    alertaUrl = lib.mkOption {
      type = lib.types.str;
      default = "http://10.118.0.1:5000";
      description = "Alerta's API on lab118-services, over the lab tunnel, for the weekly digest.";
    };
  };

  config = {
    sops.secrets = lib.genAttrs [
      "music-ingest/kuma-push-url"
      "music-ingest/navidrome-login"
      "music-ingest/alerta-key"
    ] (_: { });

    environment.systemPackages = [ musicBeet ];
    # beets' lock and logs; music-beet needs the folder before the first run.
    systemd.tmpfiles.rules = [ "d ${state}/beets 0755 root root - -" ];

    systemd.services.music-ingest = lib.recursiveUpdate (common "run") {
      description = "File slskd's downloads into the music library";
      after = [ "slskd.service" "navidrome.service" "music-ingest-index.service" ];
      requires = [ "music-ingest-index.service" ];
      serviceConfig.TimeoutStartSec = "6h";
    };

    systemd.timers.music-ingest = {
      wantedBy = [ "timers.target" ];
      # Ten minutes after the last run ended, so runs never overlap.
      timerConfig = {
        OnBootSec = "5min";
        OnUnitInactiveSec = "10min";
      };
    };

    # Once, before the first run: skipped from then on.
    systemd.services.music-ingest-index = lib.recursiveUpdate (common "index") {
      description = "Add the music library as it stands to beets";
      unitConfig.ConditionPathExists = "!${state}/indexed";
      serviceConfig.TimeoutStartSec = "6h";
    };

    systemd.services.music-ingest-digest = lib.recursiveUpdate (common "digest") {
      description = "Raise or clear the Alerta alert for songs waiting in music-review";
    };

    systemd.timers.music-ingest-digest = {
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "Mon 09:00";
        Persistent = true;
      };
    };
  };
}
