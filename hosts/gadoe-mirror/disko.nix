# Two disks (infra/terranix/hosts/gadoe-mirror.nix):
#   - scsi0, 20 GB: swap and the root file system.
#   - scsi1, 150 GB: /srv/mirror, the copies of GaDOE's instances.
{ ... }:
{
  disko.devices = {
    disk.main = {
      # By id, not /dev/sda: with two disks the guest may name either one sda
      # from boot to boot (cglt-previews learned this, LAB-172). The
      # bootloader goes here too (configuration.nix).
      device = "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi0";
      type = "disk";
      content = {
        type = "gpt";
        partitions = {
          bios = {
            size = "1M";
            type = "EF02";
          };

          swap = {
            size = "2G";
            content = {
              type = "swap";
              randomEncryption = false;
            };
          };

          root = {
            size = "100%";
            content = {
              type = "filesystem";
              format = "ext4";
              mountpoint = "/";
            };
          };
        };
      };
    };

    disk.mirror = {
      device = "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1";
      type = "disk";
      content = {
        type = "gpt";
        partitions.mirror = {
          size = "100%";
          content = {
            type = "filesystem";
            format = "ext4";
            mountpoint = "/srv/mirror";
            mountOptions = [ "noatime" "nofail" ];
          };
        };
      };
    };
  };
}
