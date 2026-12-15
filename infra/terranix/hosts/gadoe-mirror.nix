{ inputs }:
let
  mkProxmoxVm = import ../lib/proxmox-vm.nix {
    inherit inputs;
    lib = inputs.nixpkgs.lib;
  };
in
mkProxmoxVm {
  name = "gadoe-mirror";
  # Where it's created. HA may run it anywhere afterwards.
  proxmoxNode = "proxmox5";
  # A fixed id that had never been used (146), for the reason in
  # automation.nix.
  vmId = 146;
  bootstrapTemplateId = 9999;
  bootstrapTemplateNode = "proxmox8";
  macAddress = "02:01:18:00:00:10";
  # It only runs rsync, ssh and gzip streams, a few hours a night.
  cpuCores = 2;
  # A model every node can run, so live migration works between different
  # Intel generations. "host" would pin it to identical CPUs.
  cpuType = "x86-64-v2-AES";
  # 2 GB is enough for the pull; 4 GB gives nixos-anywhere's kexec installer
  # room.
  memoryMb = 4096;
  diskSizeGb = 20;
  # Disk and cloud-init drive both on shared storage, so any node can take over.
  datastore = "nas-shared";
  cloudInitDatastore = "nas-shared";
  # The copies of GaDOE's instances, at /srv/mirror (hosts/gadoe-mirror/disko.nix).
  # On nas-shared, not nas-previews: Proxmox limits nas-previews to proxmox4,
  # and an HA VM's disks must be on storage every node has. No backups: all
  # of it can be pulled again, and it holds student data that shouldn't
  # spread to backups.
  extraDisks = [
    {
      datastore = "nas-shared";
      interface = "scsi1";
      sizeGb = 150;
      backup = false;
    }
  ];
  tags = [ "homelab" "cglt" "preview" ];
  ha = {
    enable = true;
    state = "started";
    comment = "Mirror of GaDOE's CGLT instances for PR previews, managed by Terraform";
  };
}
