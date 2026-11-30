# slskd as the relay agent for the controller on Hetzner
# (facts.slskdController, slskd.lab118.xyz). The controller is what faces
# the Soulseek network: it searches and downloads, and with
# `controller.downloads` on it sends each finished file here. This agent
# only connects out to the controller.
#
# Relayed files land in /var/lib/slskd/downloads/<the source folder's name>/,
# and music-ingest takes them from there (./music-ingest.nix). Before this
# host, the agent was VM 120 on proxmox3, and a TrueNAS rsync task copied
# its downloads into Media/Unsorted.
#
# It shares nothing for now. Sharing the library, read-only, would make the
# controller a better peer on Soulseek; that's for later.
#
# Its secrets are an environment file from SOPS (slskd/env):
#   SLSKD_CONTROLLER_API_KEY and SLSKD_CONTROLLER_SECRET, the controller's
#   relay credentials, the same as the old agent's slskd.yml
#   SLSKD_USERNAME and SLSKD_PASSWORD, this agent's own web UI login
# nixpkgs' module requires the file. SLSKD_SLSK_USERNAME and _PASSWORD
# aren't needed, since an agent doesn't sign in to Soulseek.
{ config, ... }:
let
  facts = import ./facts.nix;
in
{
  # A changed env file restarts slskd, so new credentials take effect.
  sops.secrets."slskd/env".restartUnits = [ "slskd.service" ];

  # nixpkgs' module names these folders in the unit's sandbox
  # (ReadWritePaths) but doesn't make them, and the unit won't start
  # without them. music-ingest, as root, takes files out of downloads.
  systemd.tmpfiles.rules = [
    "d /var/lib/slskd/downloads 0750 slskd slskd - -"
    "d /var/lib/slskd/incomplete 0750 slskd slskd - -"
  ];

  services.slskd = {
    enable = true;
    environmentFile = config.sops.secrets."slskd/env".path;
    settings = {
      # The controller only accepts agents listed in its own config, by
      # this name, with the secret in slskd/env. The old agent on VM 120
      # was "agent", so this one takes over its entry.
      instance_name = "agent";
      directories = {
        downloads = "/var/lib/slskd/downloads";
        incomplete = "/var/lib/slskd/incomplete";
      };
      shares.directories = [ ];
      relay = {
        enabled = true;
        mode = "agent";
        controller = {
          address = facts.slskdController;
          # The controller has a self-signed certificate on its address.
          ignore_certificate_errors = true;
          downloads = true;
        };
      };
    };
  };
}
