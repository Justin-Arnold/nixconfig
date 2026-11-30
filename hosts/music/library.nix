# The library: TrueNAS's Media dataset over NFS at /mnt/media, and its
# music folder bound at /music, the path Navidrome has always used for it,
# so Navidrome's stored library path stays the same.
#
# Everything that writes to the library (music-ingest) or reads it
# (Navidrome, Explo) goes through this one mount. That way beets' writes fire
# Navidrome's folder watcher, which never sees changes made by another
# machine. That's also why it's a hard mount that stays up: an idle unmount
# would drop the watches, and a soft one could cut a write short.
#
# The services that use it require it (RequiresMountsFor), so a NAS outage
# holds them back instead of letting them write into the empty mount point.
# music-ingest also checks for /music/.music-library before it moves
# anything.
{ ... }:
let
  facts = import ./facts.nix;
in
{
  fileSystems."/mnt/media" = {
    device = facts.mediaExport;
    fsType = "nfs";
    options = [
      "nfsvers=4.1"
      "hard"
      "_netdev"
      # Boot carries on without the NAS; the units that need it wait.
      "nofail"
      "x-systemd.mount-timeout=60s"
      "nosuid"
      "nodev"
      "noexec"
    ];
  };

  fileSystems."/music" = {
    device = "/mnt/media/music";
    fsType = "none";
    options = [
      "bind"
      "nofail"
      "x-systemd.requires-mounts-for=/mnt/media"
    ];
  };
}
