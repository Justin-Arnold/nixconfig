{ inputs }:
let
  mkProxmoxVm = import ../lib/proxmox-vm.nix {
    inherit inputs;
    lib = inputs.nixpkgs.lib;
  };
in
mkProxmoxVm {
  name = "agents";
  # Where it's created. HA may run it anywhere afterwards.
  proxmoxNode = "proxmox5";
  bootstrapTemplateId = 9999;
  bootstrapTemplateNode = "proxmox8";
  macAddress = "02:01:18:00:00:06";
  # Paperclip, PostgreSQL and a Hermes instance per agent, one process each.
  cpuCores = 4;
  # A model every node can run, so live migration works between different
  # Intel generations. "host" would pin it to identical CPUs.
  cpuType = "x86-64-v2-AES";
  # Room for every Hermes agent at its 2 GB cap plus Paperclip's 4 GB. A
  # change here reboots the VM.
  memoryMb = 24576;
  diskSizeGb = 80;
  # Disk and cloud-init drive both on shared storage, so any node can take over.
  datastore = "nas-shared";
  cloudInitDatastore = "nas-shared";
  tags = [ "homelab" "agents" "paperclip" ];
  ha = {
    enable = true;
    state = "started";
    comment = "Paperclip and the Hermes agents, managed by Terraform";
    # Only these nodes have room for its 24 GiB. proxmox3 is first because
    # it runs there now, so adding the rule moved nothing. Not strict: with
    # all five down, HA may still try another node.
    nodeAffinity.nodes = {
      proxmox3 = 5;
      proxmox1 = 4;
      proxmox4 = 3;
      proxmox2 = 2;
      proxmox5 = 1;
    };
  };
}
