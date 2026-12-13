# What workbench and the hosts that reach it share: its address and its SSH
# host key. The agents log in here for their terminal and file tools
# (hosts/agents/agents.nix), and Justin's machines for the smoke test
# (home/roles/nixos.nix). Both pin this key.
{
  # An OPNsense DHCP reservation for the VM's MAC (02:01:18:00:00:07 in
  # infra/terranix/hosts/workbench.nix), so the address follows the VM.
  address = "10.0.0.153";

  # workbench's ed25519 host key (`cat /etc/ssh/ssh_host_ed25519_key.pub`
  # there, without the comment). null until it's installed; a reinstalled
  # workbench gets a new one, and nothing logs in until it's changed here.
  sshHostKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIG/RwXCbrj59Ofw70dbmSSFzna6cCONCChDX8q0mghrm";
}
