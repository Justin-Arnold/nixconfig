# gdbus emits a line on connection as well as on power changes. Check
# UPower directly so a queued event can't make us act on stale state.
on_battery() {
  [[ $(busctl --system get-property org.freedesktop.UPower \
    /org/freedesktop/UPower org.freedesktop.UPower OnBattery) == "b true" ]]
}

while IFS= read -r _; do
  if on_battery; then
    # Let input cancel the unit and ignore brief charger disconnects.
    sleep 2
    if on_battery; then
      exec systemctl suspend
    fi
  fi
done < <(stdbuf -oL gdbus monitor --system \
  --dest org.freedesktop.UPower --object-path /org/freedesktop/UPower)
