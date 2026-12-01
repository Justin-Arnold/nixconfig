# What the jellyfin host and the parts of the lab around it share.
{
  # The LAN and VPN name, which AdGuard rewrites to this VM. There's no
  # Pangolin resource: Jellyfin isn't reachable from the Internet.
  domain = "jellyfin.lab118.xyz";

  # TrueNAS's Media dataset over NFS, mounted read-only (./media.nix). The
  # films are in Movies and the series in Shows. The export is the music
  # host's, made by hand on TrueNAS; this VM's address is added to it.
  mediaExport = "10.0.0.20:/mnt/Main/Media";

  # Where the nightly backups go (./backup.nix), also exported by hand.
  backupExport = "10.0.0.20:/mnt/Main/backups/jellyfin-backups";

  # Jellyfin's own HTTP port. Only nginx reaches it, over loopback.
  jellyfinPort = 8096;

  # Who may open a connection here at all: the LAN and the road-warrior VPN.
  allowedSources = [ "10.0.0.0/24" "10.10.10.0/24" ];
}
