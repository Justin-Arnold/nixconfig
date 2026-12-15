# Infrastructure-managed hosts. `platform` selects the provisioning flow in
# scripts/provisioning/provision-host.sh; `deployTarget` is where a cloud
# `switch` connects (cloud switches never run Terraform). A Proxmox host with
# `hostAgeKey = true` installs with its own age key (HOST_AGE_KEY_FILE)
# instead of the operator key; Contabo hosts always do. `os` is "nixos"
# unless a Proxmox host says otherwise; for any other OS nixconfig only makes
# the VM, so `install` and `switch` refuse it.
{ inputs }:
let
  proxmox = file: {
    platform = "proxmox";
    module = import file { inherit inputs; };
  };
  lab118Facts = import ../../hosts/lab118-services/facts.nix;
in
{
  dockhand = proxmox ./hosts/dockhand.nix // { hostAgeKey = true; };
  dashboard = proxmox ./hosts/dashboard.nix // { hostAgeKey = true; };
  agents = proxmox ./hosts/agents.nix // { hostAgeKey = true; };
  workbench = proxmox ./hosts/workbench.nix // { hostAgeKey = true; };
  openclaw = proxmox ./hosts/openclaw.nix // { hostAgeKey = true; };
  inference = proxmox ./hosts/inference.nix // { hostAgeKey = true; };
  automation = proxmox ./hosts/automation.nix // { hostAgeKey = true; };
  cglt-previews = proxmox ./hosts/cglt-previews.nix // { hostAgeKey = true; };
  forge = proxmox ./hosts/forge.nix // { hostAgeKey = true; };
  gadoe-mirror = proxmox ./hosts/gadoe-mirror.nix // { hostAgeKey = true; };
  music = proxmox ./hosts/music.nix // { hostAgeKey = true; };
  jellyfin = proxmox ./hosts/jellyfin.nix // { hostAgeKey = true; };
  home-assistant = proxmox ./hosts/home-assistant.nix // { os = "haos"; };

  lab118-services = {
    platform = "contabo";
    module = import ./hosts/lab118-services.nix { inherit inputs; };
    deployTarget = lab118Facts.ipv4.address;
  };
}
