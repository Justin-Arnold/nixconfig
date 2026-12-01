# The films and series: TrueNAS's Media dataset over NFS, read-only at
# /media. Jellyfin's libraries are /media/Movies and /media/Shows. Jellyfin
# keeps its metadata, images and subtitles in its own data folder, so it
# never needs to write here.
#
# A hard mount that stays up, so a stream doesn't fail on a short NAS hiccup;
# Jellyfin requires it (./jellyfin.nix), so a NAS outage at boot holds
# Jellyfin back instead of letting it scan an empty folder.
{ ... }:
let
  facts = import ./facts.nix;
in
{
  fileSystems."/media" = {
    device = facts.mediaExport;
    fsType = "nfs";
    options = [
      "ro"
      "nfsvers=4.1"
      "hard"
      "_netdev"
      # Boot carries on without the NAS; Jellyfin waits for it.
      "nofail"
      "x-systemd.mount-timeout=60s"
      "nosuid"
      "nodev"
      "noexec"
    ];
  };
}
