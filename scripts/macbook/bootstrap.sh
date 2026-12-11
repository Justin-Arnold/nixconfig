#!/usr/bin/env bash
# First build of the macbook host on the MacBook, coming from the installer's
# non-flake /etc/nixos.
#
#   scripts/macbook/bootstrap.sh
#
# Checks the machine matches hosts/macbook, backs up /etc/nixos, builds, and
# shows the diff. It never switches or touches disks, EFI vars or old
# generations, so it's safe to rerun.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cache="${XDG_CACHE_HOME:-$HOME/.cache}/macbook-bootstrap"
hw=hosts/macbook/hardware-configuration.nix
backup=/etc/nixos.pre-flake
record="$cache/pre-flake-generation"
# The installer's nix might not have flakes on
nl=$'\n'
export NIX_CONFIG="${NIX_CONFIG:+$NIX_CONFIG$nl}experimental-features = nix-command flakes"

step() { printf '\n== %s\n' "$*"; }
ok() { printf 'ok    %s\n' "$*"; }
warn() { printf 'warn  %s\n' "$*"; }
stop() { printf 'stop  %s\n' "$*" >&2; exit 1; }

step "This machine"
[[ $(uname -m) == aarch64 ]] || stop "this is $(uname -m), not the MacBook: run it there"
compatible=$(tr '\0' ' ' </proc/device-tree/compatible 2>/dev/null || true)
[[ $compatible == *apple,t6001* ]] || stop "not an M1 Max (device tree: ${compatible:-none})"
[[ -e /etc/NIXOS ]] || stop "not NixOS"
(( EUID != 0 )) || stop "run it as yourself; it asks for sudo when it needs it"
[[ -f $repo/flake.nix && -f $repo/hosts/macbook/configuration.nix ]] ||
  stop "$repo isn't a nixconfig checkout with hosts/macbook"
ok "M1 Max MacBook on NixOS, nixconfig at $repo"
sudo -v

step "The hardware file"
[[ -f $repo/$hw ]] ||
  stop "no $hw: copy /etc/nixos/hardware-configuration.nix there, commit it, and run this again"
if grep -q PLACEHOLDER "$repo/$hw"; then
  stop "$hw is a placeholder, not this machine's: use /etc/nixos/hardware-configuration.nix"
fi
if command -v git >/dev/null; then git=(git); else git=(nix shell nixpkgs#git -c git); fi
"${git[@]}" -C "$repo" ls-files --error-unmatch "$hw" >/dev/null 2>&1 ||
  stop "git doesn't know $hw, so the flake can't see it: git add it"
for mount in / /boot; do
  uuid=$(findmnt -no UUID "$mount")
  grep -q "by-uuid/$uuid\"" "$repo/$hw" ||
    stop "$mount is UUID $uuid here, but $hw doesn't mount that UUID: fix $hw"
done
ok "$hw mounts this machine's / and /boot"

step "Firmware on the EFI partition"
[[ $(findmnt -no FSTYPE /boot) == vfat ]] || stop "/boot isn't the EFI partition (vfat)"
sudo test -s /boot/vendorfw/firmware.cpio ||
  stop "no /boot/vendorfw/firmware.cpio. Boot macOS, run 'curl https://alx.sh | sh', choose \"Rebuild vendor firmware package\", and come back"
ok "/boot/vendorfw/firmware.cpio is there for the initrd"

step "stateVersion"
installed=$(grep -rhoE 'system\.stateVersion *= *"[^"]+"' /etc/nixos --include='*.nix' |
  grep -oE '"[^"]+"' | tr -d '"' | head -1 || true)
# First eval of the host, eval errors show up here
wanted=$(nix eval --raw "$repo#nixosConfigurations.macbook.config.system.stateVersion")
if [[ -z $installed ]]; then
  warn "no system.stateVersion in /etc/nixos; the repo says $wanted"
elif [[ $installed != "$wanted" ]]; then
  stop "this install is stateVersion $installed, hosts/macbook says $wanted: set $installed there"
else
  ok "stateVersion $wanted, as installed"
fi

step "Backing up /etc/nixos"
if [[ ! -e $backup ]]; then
  sudo cp -a /etc/nixos "$backup"
  ok "copied /etc/nixos to $backup"
elif sudo diff -rq /etc/nixos "$backup" >/dev/null; then
  ok "$backup already matches /etc/nixos"
else
  stamped="$backup.$(date +%Y%m%d-%H%M%S)"
  sudo cp -a /etc/nixos "$stamped"
  warn "$backup differs from /etc/nixos: kept it, and copied today's to $stamped"
fi
mkdir -p "$cache"
# Only written once, a rerun after switching would record the wrong one
if [[ ! -e $record ]]; then
  current=$(readlink /nix/var/nix/profiles/system)
  printf '%s %s\n' "$current" "$(readlink -f /nix/var/nix/profiles/system)" >"$record"
fi
read -r before before_path <"$record"
ok "the installer's generation is $before ($before_path), noted in $record"

step "Space, network and power"
free=$(df --output=avail -BG /nix | tail -1 | tr -dc 0-9)
(( free >= 25 )) || stop "$free GiB free on /nix; the build needs about 25"
ok "$free GiB free on /nix"
timeout 10 bash -c '</dev/tcp/cache.nixos.org/443' 2>/dev/null || stop "can't reach cache.nixos.org"
ok "cache.nixos.org answers"
on_ac=false
for supply in /sys/class/power_supply/*; do
  if [[ $(cat "$supply/type" 2>/dev/null) == Mains && $(cat "$supply/online" 2>/dev/null) == 1 ]]; then
    on_ac=true
  fi
done
if $on_ac; then ok "on AC power"; else warn "on battery: the build takes 30-60 minutes, so plug in"; fi

step "Building the macbook system"
echo "The Asahi kernel and U-Boot have no binary cache and build here: 30-60 minutes."
cd "$cache"
# Keep going so the kernel still builds and every failure shows in one run
nixos-rebuild build --keep-going --flake "$repo#macbook"
built=$(readlink -f "$cache/result")
ok "built $built"

step "What changes from the running system"
nvd=$(nix build --no-link --print-out-paths "$repo#nixosConfigurations.macbook.pkgs.nvd")
"$nvd/bin/nvd" diff /run/current-system "$built" || warn "nvd couldn't compare them"

cat <<EOF

Nothing is switched. To boot the new system, from this session:

  1. sudo env NIX_CONFIG='experimental-features = nix-command flakes' nixos-rebuild boot --flake $repo#macbook
  2. systemctl reboot
  3. In ReGreet, pick "Hyprland (uwsm-managed)" and sign in with the same password.

To go back, choose the earlier generation in the boot menu. To make it the
default again:

  sudo /nix/var/nix/profiles/$before/bin/switch-to-configuration boot

/etc/nixos is left as it was; $backup is its copy.
EOF
