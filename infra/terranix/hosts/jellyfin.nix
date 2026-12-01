{ inputs }:
let
  mkProxmoxVm = import ../lib/proxmox-vm.nix {
    inherit inputs;
    lib = inputs.nixpkgs.lib;
  };
in
mkProxmoxVm {
  name = "jellyfin";
  # proxmox10 has the cluster's strongest iGPU (Iris Xe). HA keeps it there
  # and restarts it on a mini PC's UHD 630 if proxmox10 fails (ha below).
  proxmoxNode = "proxmox10";
  bootstrapTemplateId = 9999;
  bootstrapTemplateNode = "proxmox8";
  macAddress = "02:01:18:00:00:0f";
  # The GPU does the transcoding; the CPU does audio, subtitles, scans and
  # the trickplay images.
  cpuCores = 4;
  # A model every node can run, so the VM starts the same on the Raptor Lake
  # and the Coffee Lake nodes. "host" would differ between them.
  cpuType = "x86-64-v2-AES";
  memoryMb = 8192;
  # Jellyfin's database, metadata, trickplay images and transcode cache. The
  # films and series are on the NAS.
  diskSizeGb = 60;
  # Disk and cloud-init drive both on shared storage, so another node can
  # start it.
  datastore = "nas-shared";
  cloudInitDatastore = "nas-shared";
  machine = "q35";
  hostPci = [
    {
      device = "hostpci0";
      # One mapping with each node's iGPU at 00:02.0: the Iris Xe on
      # proxmox10, the UHD 630 on proxmox5 and proxmox3. Each of those nodes
      # gives its iGPU to vfio-pci at boot (by hand, in the vault's node
      # notes), so starting the VM never pulls it from the host's driver.
      mapping = "jellyfin-gpu";
      pcie = true;
      # Not the VM's display: the console stays on the emulated VGA.
      xvga = false;
    }
  ];
  tags = [ "homelab" "media" "jellyfin" ];
  ha = {
    enable = true;
    state = "started";
    comment = "Jellyfin with an iGPU, managed by Terraform";
    # Only the nodes in the jellyfin-gpu mapping, best GPU first. When
    # proxmox10 comes back, HA moves the VM back to it, with a minute or two
    # of downtime.
    nodeAffinity = {
      nodes = {
        proxmox10 = 3;
        proxmox5 = 2;
        proxmox3 = 1;
      };
      strict = true;
    };
  };
}
