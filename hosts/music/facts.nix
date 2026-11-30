# What the music host and the parts of the lab around it share.
{
  # The LAN and VPN names, which AdGuard rewrites to this VM. Navidrome is
  # music.lab118.xyz and Explo's web UI is explo.lab118.xyz. From outside,
  # Navidrome stays music.servicestack.xyz through Pangolin, so the phone
  # apps keep working.
  domain = "music.lab118.xyz";
  exploDomain = "explo.lab118.xyz";

  # TrueNAS's Media dataset over NFS: the library is its music folder, and
  # music-ingest also writes to Unsorted and music-review there. The export
  # is made by hand on TrueNAS, to this VM's address only. Check the path
  # when it's made.
  mediaExport = "10.0.0.20:/mnt/Main/Media";

  # Where the nightly backups go (./backup.nix), also exported by hand.
  backupExport = "10.0.0.20:/mnt/Main/backups/music-backups";

  # Navidrome's port. Pangolin's Newt reaches it directly for
  # music.servicestack.xyz; the LAN and the VPN go through nginx.
  navidromePort = 4533;

  # Explo's web UI, behind nginx.
  exploPort = 7288;

  # The slskd controller on Hetzner (slskd.lab118.xyz), which faces the
  # Soulseek network. This host runs slskd as its relay agent, and the
  # controller sends it every finished download.
  slskdController = "https://5.161.244.23:5031";

  # Who may open a connection here at all: the LAN and the road-warrior VPN.
  allowedSources = [ "10.0.0.0/24" "10.10.10.0/24" ];

  # The home site's Newt (the pangolin-newt VM). It's inside the LAN range,
  # so it's named on its own: it may reach Navidrome and nothing else.
  pangolinNewt = "10.0.0.72";
}
