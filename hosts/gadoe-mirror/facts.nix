# What gadoe-mirror's modules share, and what cglt-previews needs to reach it.
# GaDOE's own specifics (the VPN gateway, the servers' names, addresses and
# host keys) aren't here: nixconfig is public, so they're in
# secrets/hosts/gadoe-mirror.yaml.
{
  # An OPNsense DHCP reservation for the VM's MAC (02:01:18:00:00:10 in
  # infra/terranix/hosts/gadoe-mirror.nix). cglt-previews' fence names it too
  # (hosts/cglt-previews/facts.nix, gadoeMirror).
  address = "10.0.0.158";

  # cglt-previews, the only host that reads the copies (as readUser).
  previews = "10.0.0.156";

  # Where SSH may come from besides cglt-previews: the LAN and the
  # road-warrior VPN.
  adminSources = [ "10.0.0.0/24" "10.10.10.0/24" ];

  # The copies, one folder per preview tag, laid out like the server's
  # /var/www/html, with .mirror/ beside them for the dump and meta.json.
  mirrorRoot = "/srv/mirror";

  # Runs the pull's ssh and rsync, and owns the copies.
  pullUser = "gadoe-mirror";
  # cglt-previews' snapshot.sh logs in as this user, with one key, and can
  # only read (mirror-serve).
  readUser = "mirror-read";
  readKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHbtlJReBP5GRVzIzPpeJkO1lmI6fhH60kRhp8pVuNZa mirror-read";
}
