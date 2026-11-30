# Navidrome serves the library at /music.
#
# - From home: music.lab118.xyz, through nginx (./endpoints.nix).
# - From outside: music.servicestack.xyz, a Pangolin resource whose target
#   is this host's port 4533. Only Pangolin's Newt may reach that port
#   (./configuration.nix).
#
# Its database came over from the old Navidrome VM (VM 124 on proxmox1), so
# plays, stars, playlists and shares carried on. That's why the library
# path is still /music. How the move was done is in Justin's vault,
# 02. Areas/Homelab/Hosts/music.md.
#
# music-ingest's writes go through the same NFS mount, so Navidrome's folder
# watcher sees them, and music-ingest also asks for a scan after it files
# anything. The hourly scan schedule catches whatever reached the NAS some
# other way, over SMB for example.
{ ... }:
let
  facts = import ./facts.nix;
in
{
  services.navidrome = {
    enable = true;
    settings = {
      # All addresses, but the firewall lets only Pangolin's Newt and
      # loopback (nginx) reach it.
      Address = "0.0.0.0";
      Port = facts.navidromePort;
      MusicFolder = "/music";
      EnableSharing = true;
      Scanner.Schedule = "@every 1h";
    };
  };

  systemd.services.navidrome.unitConfig.RequiresMountsFor = [ "/music" ];
}
