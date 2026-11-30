# Nightly backups of the music host's databases (roles.sqliteBackup) to an
# NFS share on the NAS, through SQLite's online backup. Archives are
# encrypted to this host's key and the operator key, so either can restore
# them, and an Uptime Kuma push monitor hears about every run.
#
# - Navidrome's database holds plays, stars, playlists and shares. The
#   music itself is on the NAS and isn't copied here.
# - beets' library is what music-ingest checks duplicates against.
# - slskd's transfers record what the agent received.
#
# Explo keeps nothing of its own: its settings are in SOPS.
{ config, ... }:
let
  facts = import ./facts.nix;
  mountPoint = "/mnt/music-backups";

  # Operator key: can decrypt every archive for recovery off this host.
  operatorAgeRecipient = "age1ljfvx33psxcat4wwjpq6u26f5fv9jzntg8z266mhykpxh78upalqxfflz3";
in
{
  # Mounted on first use and dropped when idle, so a NAS outage only fails
  # the backup run instead of hanging boot or other services.
  fileSystems.${mountPoint} = {
    device = facts.backupExport;
    fsType = "nfs";
    options = [
      "nfsvers=4.1"
      "x-systemd.automount"
      "noauto"
      "nofail"
      "_netdev"
      "x-systemd.idle-timeout=10min"
      "x-systemd.mount-timeout=30s"
      # Writes go to a temporary name and are read back before they count.
      "soft"
      "timeo=100"
      "retrans=3"
      "nosuid"
      "nodev"
      "noexec"
    ];
  };

  sops.secrets."kuma/backup-push-url" = { };

  roles.sqliteBackup = {
    enable = true;
    name = "music";
    destination = mountPoint;
    databases = {
      navidrome = "/var/lib/navidrome/navidrome.db";
      beets = config.music.ingest.beetsLibrary;
      slskd-transfers = "/var/lib/slskd/data/transfers.db";
    };
    recipients = [ operatorAgeRecipient ];
    units = [ "navidrome.service" "slskd.service" "music-ingest.timer" ];
    metadata = {
      navidromeVersion = config.services.navidrome.package.version;
      beetsVersion = config.music.ingest.beets.version;
    };
    pushUrlFile = config.sops.secrets."kuma/backup-push-url".path;
  };
}
