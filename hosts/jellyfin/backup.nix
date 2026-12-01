# Nightly backups of Jellyfin's database and settings (roles.sqliteBackup)
# to an NFS share on the NAS, through SQLite's online backup. Archives are
# encrypted to this host's key and the operator key, so either can restore
# them, and an Uptime Kuma push monitor hears about every run.
#
# - jellyfin.db holds the users, libraries, played and favourite state,
#   playlists and collections.
# - The config folder holds the server's settings (system.xml, network.xml
#   and the rest).
# - The plugins folder holds the installed plugins and their settings.
#
# The metadata, images and trickplay images aren't copied: a library scan
# makes them again. Neither are the films and series, which are on the NAS.
{ config, ... }:
let
  facts = import ./facts.nix;
  mountPoint = "/mnt/jellyfin-backups";
  jellyfin = config.services.jellyfin;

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
    name = "jellyfin";
    destination = mountPoint;
    databases.jellyfin = "${jellyfin.dataDir}/data/jellyfin.db";
    files = {
      jellyfin-config = jellyfin.configDir;
      jellyfin-plugins = "${jellyfin.dataDir}/plugins";
    };
    recipients = [ operatorAgeRecipient ];
    units = [ "jellyfin.service" ];
    metadata.jellyfinVersion = jellyfin.package.version;
    pushUrlFile = config.sops.secrets."kuma/backup-push-url".path;
  };
}
