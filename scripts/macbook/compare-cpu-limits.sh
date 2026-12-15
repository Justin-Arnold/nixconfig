#!/usr/bin/env bash
# Run on battery in Power Saver. Keep brightness and workload steady for
# three minutes. Only the writes to the two CPU limits need sudo.
set -euo pipefail

battery=/sys/class/power_supply/macsmc-battery
cpu=/sys/devices/system/cpu/cpufreq
limits=("$cpu"/policy{2,6}/scaling_max_freq)
on_battery() {
  [[ $(<"$battery/status") == Discharging && $(powerprofilesctl get) == power-saver ]] ||
    { echo "Unplug the MacBook and select Battery Saver first." >&2; exit 1; }
}
on_battery
original=$(<"${limits[0]}")
for limit in "${limits[@]}"; do
  policy=${limit%/*}
  [[ $(<"$policy/scaling_driver") == apple-cpufreq &&
     $(<"$limit") == "$original" && ($original == 3036000 || $original == 1980000) ]] ||
    { echo "Unexpected CPU policy at $policy" >&2; exit 1; }
  for freq in 1980000 2208000 3036000; do
    [[ " $(<"$policy/scaling_available_frequencies") " == *" $freq "* ]] ||
      { echo "$freq unavailable on $policy" >&2; exit 1; }
  done
done

set_limit() {
  printf '%s\n' "$1" | sudo tee "${limits[@]}" >/dev/null
}
restore() {
  if [[ $(powerprofilesctl get) == balanced && $original == 1980000 ]]; then
    set_limit 3036000
  else
    set_limit "$original"
  fi
}
sudo -v
trap restore EXIT
trap 'exit 1' HUP INT TERM

# Repeat in reverse order to reduce bias from changes over time.
declare -A totals=()
for freq in 3036000 1980000 2208000 2208000 1980000 3036000; do
  on_battery
  echo "Sampling at $((freq / 1000)) MHz..."
  set_limit "$freq"
  sleep 5
  for ((i=0; i<25; i++)); do
    [[ $(<"${limits[0]}") == "$freq" && $(<"${limits[1]}") == "$freq" &&
       $(<"$battery/status") == Discharging ]] ||
      { echo "CPU limit or power source changed. Stopping." >&2; exit 1; }
    watts=$(<"$battery/power_now")
    totals[$freq]=$((${totals[$freq]:-0} - watts))
    sleep 1
  done
done
on_battery
for freq in 3036000 2208000 1980000; do
  awk -v mhz="$((freq / 1000))" -v total="${totals[$freq]}" \
    'BEGIN { printf "%d MHz: %.2f W average battery draw\n", mhz, total / 50000000 }'
done
