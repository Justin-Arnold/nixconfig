{ inputs }:
let
  mkProxmoxVm = import ../lib/proxmox-vm.nix {
    inherit inputs;
    lib = inputs.nixpkgs.lib;
  };
in
mkProxmoxVm {
  name = "music";
  # Where it's created. HA may run it anywhere afterwards.
  proxmoxNode = "proxmox7";
  bootstrapTemplateId = 9999;
  bootstrapTemplateNode = "proxmox8";
  macAddress = "02:01:18:00:00:0e";
  # beets' imports (fingerprinting, ReplayGain) and Navidrome's transcoding
  # share these.
  cpuCores = 4;
  # A model every node can run, so live migration works between different
  # Intel generations. "host" would pin it to identical CPUs.
  cpuType = "x86-64-v2-AES";
  memoryMb = 8192;
  # The library is on the NAS. This disk holds the databases and slskd's
  # downloads until music-ingest files them, whole albums at a time.
  diskSizeGb = 80;
  # Disk and cloud-init drive both on shared storage, so any node can take over.
  datastore = "nas-shared";
  cloudInitDatastore = "nas-shared";
  tags = [ "homelab" "music" ];
  ha = {
    enable = true;
    state = "started";
    comment = "Navidrome, slskd's agent, Explo and music-ingest, managed by Terraform";
  };
}
