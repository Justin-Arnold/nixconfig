# Called every five minutes independently of the pull. Kuma notices a missing
# heartbeat even when this machine is down. Never send journal or database data.
set -euo pipefail

health() {
    if ! systemctl is-active --quiet gadoe-mirror-pull.timer; then
        echo "Nightly timer inactive"
        return
    fi
    if systemctl is-failed --quiet gadoe-mirror-pull.service gadoe-mirror-vpn.service; then
        echo "Pull or VPN failed"
        return
    fi

    local tag dir pulling=no
    if [[ $(systemctl show -p ActiveState --value gadoe-mirror-pull.service) == activating ]]; then
        pulling=yes
    fi
    for tag in "$@"; do
        dir="$MIRROR_ROOT/$tag/.mirror"
        # A running rsync marks its files partial. Do not hide an indefinitely
        # stalled job, even if the database finished before rsync began.
        if ! test -s "$dir/dump.sql.gz" || ! jq -e --arg tag "$tag" --arg pulling "$pulling" '
            def recent: type == "number" and . <= now + 300 and . > now - 26*3600;
            .tag == $tag and (.dump.finished_epoch | recent)
            and (.files.updated | fromdateiso8601 | recent)
            and ($pulling == "yes" or
                 (.files.state == "complete" and (.files.updated | fromdateiso8601) >= .dump.finished_epoch))
        ' "$dir/meta.json" >/dev/null 2>&1; then
            echo "$tag stale, incomplete or missing"
            return
        fi
    done
    echo OK
}

message=$(health "$@")
status=up
if [[ "$message" != OK ]]; then
    status=down
    echo "$message" >&2
fi

# Keep the push URL out of process arguments and the journal.
printf 'url = "%s"\n' "$(<"$CREDENTIALS_DIRECTORY/push-url")" |
    curl --config - --silent --fail --max-time 20 --retry 2 --get \
        --data-urlencode "status=$status" --data-urlencode "msg=$message" |
    jq -e '.ok == true' >/dev/null
