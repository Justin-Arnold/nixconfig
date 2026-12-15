# WorkingDirectory is the cpufreq directory. Policy 0 is the efficiency
# cluster. Leave it, boost and schedutil alone. Frequencies are in kHz.
policies=(policy2 policy6)
cap=1980000

restore() {
  local policy saved limit
  for policy in "${policies[@]}"; do
    saved="$RUNTIME_DIRECTORY/$policy"
    limit="$policy/scaling_max_freq"
    [[ -f $saved ]] || continue
    # Respect a limit someone else set while Battery Saver was active.
    if [[ $(<"$limit") == "$cap" ]]; then
      cat "$saved" > "$limit"
    fi
    rm -f "$saved"
  done
}

apply() {
  local profile policy saved limit current
  profile=$(powerprofilesctl get)
  if [[ $profile != power-saver ]]; then
    restore
    return
  fi

  for policy in "${policies[@]}"; do
    saved="$RUNTIME_DIRECTORY/$policy"
    limit="$policy/scaling_max_freq"
    [[ ! -f $saved ]] || continue
    current=$(<"$limit")
    (( current > cap )) || continue
    printf '%s\n' "$current" > "$saved"
    printf '%s\n' "$cap" > "$limit"
  done
}

case "$1" in
  follow)
    # Fail before making any changes if a kernel update changes the layout.
    for policy in "${policies[@]}"; do
      [[ $(<"$policy/scaling_driver") == apple-cpufreq &&
         " $(<"$policy/scaling_available_frequencies") " == *" $cap "* ]] || {
        echo "Unsupported $policy for the MacBook CPU limit" >&2
        exit 1
      }
    done
    apply
    # Re-read the authoritative profile on connection, owner changes and
    # property changes. Never use message contents as privileged input.
    while IFS= read -r _; do
      apply
    done < <(stdbuf -oL gdbus monitor --system \
      --dest org.freedesktop.UPower.PowerProfiles \
      --object-path /org/freedesktop/UPower/PowerProfiles)
    ;;
  restore) restore ;;
  *) exit 64 ;;
esac
