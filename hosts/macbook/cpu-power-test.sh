# Run the listener against fake policy files. Each monitor line triggers a
# fresh profile read, just like a D-Bus notification.
set -euo pipefail
listener=$1
export RUNTIME_DIRECTORY="$PWD/run"
mkdir run policy{0,2,6}
echo 2064000 >policy0/scaling_max_freq
for policy in policy2 policy6; do
  echo apple-cpufreq >"$policy/scaling_driver"
  echo '600000 1980000 2208000 3036000' >"$policy/scaling_available_frequencies"
  echo 3036000 >"$policy/scaling_max_freq"
done

powerprofilesctl() {
  local n
  n=$(<index)
  echo "$((n+1))" >index
  sed -n "${n}p" profiles
}
export -f powerprofilesctl
# Each event after the initial read consumes another line from profiles.
printf '#!%s\ntail -n +2 profiles\n' "$BASH" >gdbus
chmod +x gdbus
export PATH="$PWD:$PATH"
follow() {
  echo 1 >index
  printf '%s\n' "$@" >profiles
  bash -euo pipefail "$listener" follow
}
check() {
  [[ $(<policy0/scaling_max_freq) == 2064000 ]]
  [[ $(<policy2/scaling_max_freq) == "$1" ]]
  [[ $(<policy6/scaling_max_freq) == "$2" ]]
}

echo 2208000 >policy6/scaling_max_freq
follow balanced power-saver power-saver
check 1980000 1980000
follow power-saver balanced
check 3036000 2208000
# Preserve stricter limits and manual changes on service shutdown.
echo 1752000 >policy6/scaling_max_freq
follow power-saver
check 1980000 1752000
echo 2448000 >policy2/scaling_max_freq
bash -euo pipefail "$listener" restore
check 2448000 1752000
follow power-saver
bash -euo pipefail "$listener" restore
check 2448000 1752000
# A missing frequency must fail before changing either cluster.
echo '600000 3036000' >policy6/scaling_available_frequencies
if follow power-saver; then exit 1; fi
check 2448000 1752000
