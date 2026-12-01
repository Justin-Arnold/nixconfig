{ inputs, lib }:
{
  name,
  proxmoxNode,
  vmId ? null,
  # The NixOS bootstrap template every NixOS VM is cloned from.
  bootstrapTemplateId ? null,
  bootstrapTemplateNode ? null,
  # Instead of a template, a disk image to boot, for a VM whose OS nixconfig
  # doesn't manage (Home Assistant OS): its file ID, "<datastore>:import/<file>".
  # It becomes scsi0 when the VM is created and is never read again, so the
  # file can go once the VM exists. Such a VM boots UEFI without Secure Boot
  # and has no cloud-init.
  diskImage ? null,
  macAddress,
  cpuCores ? 2,
  cpuType ? null,
  memoryMb ? 2048,
  diskSizeGb ? 20,
  datastore ? "local-lvm",
  # Whether Proxmox backup jobs (vzdump) include the disk. false turns the
  # disk's `backup` flag off, so even a job that covers every VM skips it.
  diskBackup ? true,
  # Where the cloud-init drive lives. The provider defaults it to local-lvm,
  # which ties the VM to its first node: HA can't recover it elsewhere and
  # migration has to copy it. HA VMs should put it on the same shared storage
  # as the disk.
  cloudInitDatastore ? null,
  bridge ? "vmbr0",
  vlanId ? null,
  tags ? [ "homelab" ],
  targetUser ? "root",
  ignoreBootstrapKeyChanges ? true,
  # { enable; state ? "started"; comment ? ...; nodeAffinity ? null; }.
  # nodeAffinity = { nodes = { <node> = <priority>; ... }; strict ? false; }
  # becomes an HA node-affinity rule: HA prefers the highest priority, and a
  # strict rule never runs the VM anywhere else. (Proxmox VE 9 replaced HA
  # groups with these rules.)
  ha ? { enable = false; },
  lifecycleIgnoreChanges ? [ ],
  # QEMU machine type; null keeps the provider's default (i440fx). PCIe
  # passthrough needs "q35".
  machine ? null,
  # PCI devices passed through to the VM, as the provider's hostpci blocks:
  # { device = "hostpci0"; mapping = "<resource mapping>"; pcie = true; ... }.
  # A VM with one can only start on a node that has the device. So it's an HA
  # resource only with a strict ha.nodeAffinity and a mapping for every
  # device, and each node the rule names needs an entry in each mapping
  # (Datacenter, Resource Mappings). Nix can't see the mappings, so that last
  # part is on whoever writes the rule. Such a VM can't move live: HA
  # restarts it on the next node instead.
  hostPci ? [ ],
  # More disks after scsi0, each { datastore; interface; sizeGb; backup ? true; }.
  # They're raw images with discard on, so the guest's TRIM frees space on
  # file storage (NFS) too.
  extraDisks ? [ ],
}:
let
  hasManagedDisk = diskSizeGb != null;
  fromImage = diskImage != null;
  haEnabled = (ha.enable or false);
  haNodeAffinity = ha.nodeAffinity or null;
  haStrict = haNodeAffinity != null && (haNodeAffinity.strict or false);
  effectiveLifecycleIgnoreChanges =
    lifecycleIgnoreChanges
    ++ lib.optional (ignoreBootstrapKeyChanges && !fromImage) "initialization[0].user_account[0].keys"
    # Only the VM's creation reads the image.
    ++ lib.optional fromImage "disk[0].import_from";
  effectiveVmLifecycleIgnoreChanges =
    effectiveLifecycleIgnoreChanges
    ++ lib.optional haEnabled "node_name";
  networkDevice =
    {
      bridge = bridge;
      disconnected = false;
      enabled = true;
      firewall = false;
      mac_address = macAddress;
      model = "virtio";
      mtu = 0;
      queues = 0;
      rate_limit = 0;
      trunks = "";
      vlan_id = if vlanId != null then vlanId else 0;
    };
in
assert lib.assertMsg (!(haEnabled && hostPci != [ ]) || (haStrict && lib.all (d: d ? mapping) hostPci))
  "${name}: a VM with a passed-through PCI device can be an HA resource only with a strict ha.nodeAffinity, and with a PCI mapping (not a raw device ID) for each device; the rule may only name nodes that have every mapped device.";
assert lib.assertMsg (haNodeAffinity == null || (haEnabled && (haNodeAffinity.nodes or { }) != { }))
  "${name}: ha.nodeAffinity needs ha.enable and at least one node.";
assert lib.assertMsg (!(ha ? group))
  "${name}: Proxmox VE 9 replaced HA groups with HA rules; use ha.nodeAffinity.";
assert lib.assertMsg (hostPci == [ ] || machine == "q35")
  "${name}: PCIe passthrough needs machine = \"q35\".";
assert lib.assertMsg ((bootstrapTemplateId != null) != fromImage)
  "${name}: give either bootstrapTemplateId (a NixOS VM) or diskImage, not both or neither.";
assert lib.assertMsg (!fromImage || hasManagedDisk)
  "${name}: a VM from a disk image needs diskSizeGb for the imported disk.";
{
  terraform.required_version = ">= 1.6.0";

  terraform.backend.s3 = { };

  terraform.required_providers = {
    proxmox = {
      source = "bpg/proxmox";
      # proxmox_haresource (below) is the short resource name added in
      # 0.100.0; 0.123.1 is the oldest release here known to have
      # proxmox_harule.
      version = ">= 0.123.1";
    };
  };

  provider.proxmox = { };

  variable.bootstrap_public_key = {
    type = "string";
    description = "Public SSH key injected into the cloud-init user.";
  };

  resource =
    {
      proxmox_virtual_environment_vm.${name} =
        ({
          name = name;
          node_name = proxmoxNode;
          on_boot = true;
          bios = if fromImage then "ovmf" else "seabios";
          boot_order = [ "scsi0" ];

          serial_device = [
            {
              device = "socket";
            }
          ];

          cpu = {
            cores = cpuCores;
          } // lib.optionalAttrs (cpuType != null) {
            type = cpuType;
          };
          memory.dedicated = memoryMb;

          tags = tags;

          network_device = [
            networkDevice
          ];

          agent.enabled = true;
        }
        // lib.optionalAttrs (!fromImage) {
          clone = {
            vm_id = bootstrapTemplateId;
            full = true;
          } // lib.optionalAttrs (bootstrapTemplateNode != null) {
            node_name = bootstrapTemplateNode;
          };

          initialization = {
            ip_config.ipv4 = {
              address = "dhcp";
            };
            user_account = {
              username = targetUser;
              keys = [ "\${var.bootstrap_public_key}" ];
            };
          } // lib.optionalAttrs (cloudInitDatastore != null) {
            datastore_id = cloudInitDatastore;
          };
        }
        // lib.optionalAttrs fromImage {
          # UEFI variables, on the disk's storage so HA can move the VM.
          efi_disk = {
            datastore_id = datastore;
            file_format = "raw";
            type = "4m";
            pre_enrolled_keys = false;
          };
        }
        // lib.optionalAttrs (effectiveVmLifecycleIgnoreChanges != [ ]) {
          lifecycle.ignore_changes = effectiveVmLifecycleIgnoreChanges;
        }
        // lib.optionalAttrs hasManagedDisk {
          disk = [
            ({
              datastore_id = datastore;
              interface = "scsi0";
              size = diskSizeGb;
            }
            // lib.optionalAttrs fromImage { import_from = diskImage; }
            // lib.optionalAttrs (!diskBackup) { backup = false; })
          ] ++ map (extra: {
            datastore_id = extra.datastore;
            interface = extra.interface;
            size = extra.sizeGb;
            file_format = "raw";
            discard = "on";
          } // lib.optionalAttrs (!(extra.backup or true)) { backup = false; }) extraDisks;
        }
        // lib.optionalAttrs (machine != null) { inherit machine; }
        // lib.optionalAttrs (hostPci != [ ]) { hostpci = hostPci; }
        // (if vmId == null then { } else { vm_id = vmId; }));
    }
    // lib.optionalAttrs haEnabled {
      proxmox_haresource.${name} =
        {
          resource_id = "vm:\${proxmox_virtual_environment_vm.${name}.vm_id}";
          state = ha.state or "started";
          comment = ha.comment or "Managed by Terraform";
        };
    }
    // lib.optionalAttrs (haNodeAffinity != null) {
      proxmox_harule.${name} = {
        rule = name;
        type = "node-affinity";
        # A rule may only name resources HA already manages; referring to the
        # HA resource also makes Terraform create the rule after it.
        resources = [ "\${proxmox_haresource.${name}.resource_id}" ];
        nodes = haNodeAffinity.nodes;
        strict = haStrict;
        comment = haNodeAffinity.comment or "Where ${name} may run, managed by Terraform";
      };
    };

  output.name.value = "\${proxmox_virtual_environment_vm.${name}.name}";
  output.node_name.value = proxmoxNode;
  output.vm_id.value = "\${proxmox_virtual_environment_vm.${name}.vm_id}";
  output.mac_address.value = macAddress;
  output.target_user.value = targetUser;
  output.ha_enabled.value = haEnabled;
}
