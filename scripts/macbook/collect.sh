#!/usr/bin/env bash
# Grabs the stuff hosts/macbook needs from the MacBook itself (hardware
# config, stateVersion, displays, LEDs, power) into ~/macbook-facts.txt.
# Read only. Run it from a terminal in the desktop session.
#
#   bash scripts/macbook/collect.sh
#
# Secret-looking lines get redacted, but look it over before sharing.
set -u
out="$HOME/macbook-facts.txt"
sudo -v || { echo "sudo is needed to read /boot"; exit 1; }
s() { printf '\n===== %s =====\n' "$*"; }
{
s system
uname -a
getconf PAGESIZE 2>/dev/null || grep -m1 KernelPageSize /proc/self/smaps
nixos-version; hostname
tr -d '\0' </proc/device-tree/model; echo
tr '\0' ' ' </proc/device-tree/compatible; echo
cat /proc/cmdline
s stateVersion
grep -rn stateVersion /etc/nixos --include='*.nix'
s /etc/nixos
ls -la /etc/nixos /etc/nixos/apple-silicon-support
grep -rhoE '(tag|version|rev) = "[^"]+"' /etc/nixos/apple-silicon-support/packages/linux-asahi/ 2>/dev/null | head -4
s hardware-configuration.nix
cat /etc/nixos/hardware-configuration.nix
s configuration.nix, secret-looking lines redacted
sed -E 's/^([^#]*(password|passwd|psk|secret|token|hashed|private)[^=]*=).*/\1 <redacted>/I' /etc/nixos/configuration.nix
s disks
lsblk -o NAME,SIZE,FSTYPE,LABEL,UUID,PARTUUID,MOUNTPOINTS
findmnt -no SOURCE,FSTYPE,UUID,OPTIONS / /boot
s ESP
sudo ls -la /boot /boot/vendorfw /boot/loader/entries /boot/m1n1
s generations
ls -ld /nix/var/nix/profiles/system*
readlink -f /run/current-system /run/booted-system
s displays
for c in /sys/class/drm/card*-*; do printf '%s %s %s\n' "${c##*/}" "$(cat "$c/status")" "$(tr '\n' ' ' <"$c/modes")"; done
kscreen-doctor -o 2>&1 | sed 's/\x1b\[[0-9;]*m//g' | head -40
s backlight and leds
for d in /sys/class/backlight/* /sys/class/leds/*; do printf '%s %s/%s\n' "$d" "$(cat "$d/brightness" 2>/dev/null)" "$(cat "$d/max_brightness" 2>/dev/null)"; done
s power
for p in /sys/class/power_supply/*; do echo "-- $p"; for f in type online status capacity charge_control_end_threshold charge_control_start_threshold charge_behaviour; do [ -r "$p/$f" ] && echo "$f=$(cat "$p/$f")"; done; done
powerprofilesctl list 2>&1
grep -H . /sys/devices/system/cpu/cpufreq/policy*/scaling_governor 2>/dev/null
cat /sys/power/mem_sleep /sys/power/state
s input
grep -H . /sys/module/hid_apple/parameters/* 2>/dev/null || echo "hid_apple not loaded"
ls /dev/input/by-path/ 2>/dev/null
s audio
wpctl status 2>&1 | sed -n '1,40p'
systemctl status speakersafetyd --no-pager 2>&1 | head -5
s network
nmcli -t -f DEVICE,TYPE,STATE device 2>&1
rfkill list 2>&1
resolvectl status 2>&1 | grep -E 'resolv.conf mode|Current DNS|DNS Servers'
s services
systemctl list-units --type=service --state=running --no-pager --plain --no-legend | awk '{print $1}'
s nix
nix --version
nix config show 2>/dev/null | grep -E '^(experimental-features|substituters|trusted-users|max-jobs|cores) '
sudo nix-channel --list
df -h / /boot /nix; free -h; nproc
command -v git gh curl || true
s kernel modules
lsmod | awk 'NR>1{print $1}' | grep -Ei 'apple|asahi|brcm|bt|macsmc|dcp|avd|snd|hid' | sort | tr '\n' ' '; echo
} 2>&1 | tee "$out"
echo; echo "Saved to $out"
