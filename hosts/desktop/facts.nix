# What the machines that reach the desktop need: its address and its SSH host
# key. home/apps/desktop-development pins the key on Linux and macOS.
{
  # From Kea on OPNsense. It needs a reservation for eno1's MAC to stay put.
  address = "10.0.0.139";

  # The desktop's ed25519 host key (`cat /etc/ssh/ssh_host_ed25519_key.pub`
  # there, without the comment). A reinstall makes a new one, and the laptop
  # refuses the desktop until it's changed here.
  sshHostKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHthDTksvPQux3nvDnHlehYtgRcwq+FRviO4Y++rCJ60";
}
