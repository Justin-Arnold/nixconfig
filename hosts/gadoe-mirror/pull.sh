# gadoe-mirror-pull: copy CGLT's instances on GaDOE's servers into $MIRROR_ROOT/<tag>/, laid out
# like the server's /var/www/html, with the database in .mirror/dump.sql.gz and what's known
# about it in .mirror/meta.json. cglt-previews' snapshot.sh reads them (dump_auth: mirror).
#
# Runs as gadoe-mirror-pull.service, once gadoe-mirror-vpn.service has the VPN up (pull.nix).
# The phases go across every instance in this order, so both databases land before the long file
# copy starts:
#   config  the app's config files and folders (they hold the database login, read on the server)
#   dump    meta (MySQL version, sql_mode, sizes, `php -v`), then mysqldump, gzipped on the server
#   files   the upload and vendor folders
# MIRROR_TAGS and MIRROR_PHASES (space-separated) narrow a run.
#
# Resumable: rsync keeps partly sent files in .rsync-partial and skips what's already here, and
# a dump newer than MIRROR_DUMP_MAX_AGE_H hours isn't taken again. A pull that stops halfway
# leaves the last good dump and meta.json in place; meta.json's files.state says whether the
# files are complete or partial.
#
# Exit status: 0, or 1 for a failure worth retrying (the service restarts), or 10 when the
# sparklsalt login is refused, so a wrong password isn't retried until the account locks.
set -euo pipefail
shopt -s inherit_errexit

root=${MIRROR_ROOT:?}
instances=${MIRROR_INSTANCES:?}
servers=${MIRROR_SERVERS:?}
known_hosts=${MIRROR_KNOWN_HOSTS:?}
password_file=${MIRROR_PASSWORD_FILE:?}
remote_db=${MIRROR_REMOTE_DB:?}
max_age_h=${MIRROR_DUMP_MAX_AGE_H:-12}
read -r -a phases <<<"${MIRROR_PHASES:-config dump files}"
read -r -a tags <<<"${MIRROR_TAGS:-}"
[ "${#tags[@]}" -gt 0 ] || mapfile -t tags < <(jq -r 'keys_unsorted[]' "$instances")

docroot=/var/www/html
login=sparklsalt

log() { printf '%s\n' "$*"; }
die() {
	printf 'error: %s\n' "$1" >&2
	exit "${2:-1}"
}
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

field() { jq -r --arg t "$1" --arg f "$2" '.[$t][$f] | if type == "array" then .[] else . end' "$instances"; }
server_ip() { awk -v t="$1" '$1 == t { print $2 }' "$servers"; }

ssh_opts=(-F /dev/null -o "UserKnownHostsFile=$known_hosts" -o GlobalKnownHostsFile=/dev/null
	-o StrictHostKeyChecking=yes -o PubkeyAuthentication=no
	-o PreferredAuthentications=password,keyboard-interactive -o NumberOfPasswordPrompts=1
	-o ServerAliveInterval=30 -o ServerAliveCountMax=6 -o ConnectTimeout=30)
# sshpass reads the password from the sops secret; it's never on a command line or printed.
remote() {
	local ip=$1 rc=0
	shift
	sshpass -f "$password_file" ssh "${ssh_opts[@]}" "$login@$ip" "$@" || rc=$?
	# sshpass: 5 means the password was refused.
	[ "$rc" -ne 5 ] || die "$login@$ip refused the password; not retrying (check sparklsalt/password in sops)" 10
	return "$rc"
}
rsync_ssh="sshpass -f $password_file ssh ${ssh_opts[*]}"

# rsync_from <ip> <path under docroot> <tag> [rsync args...]: -R keeps the path under the tag's
# folder. Ownership is ours; modes are the server's, plus group read for mirror-read.
rsync_from() {
	local ip=$1 path=$2 tag=$3
	shift 3
	rsync -aR --no-o --no-g --chmod=g+rX --delete --partial --partial-dir=.rsync-partial \
		--timeout=300 --info=stats1 -e "$rsync_ssh" "$@" \
		"$login@$ip:$docroot/./$path" "$root/$tag/"
}

meta_file() { printf '%s/%s/.mirror/meta.json' "$root" "$1"; }
# meta_update <tag> <jq filter> [jq args...]: rewrite meta.json in one step.
meta_update() {
	local f
	f=$(meta_file "$1")
	shift
	{ [ -f "$f" ] && cat "$f" || echo '{}'; } | jq "$@" >"$f.tmp"
	mv "$f.tmp" "$f"
}

pull_config() {
	local tag=$1 ip=$2 path
	log "== $tag: config"
	while IFS= read -r path; do
		rsync_from "$ip" "$path" "$tag"
	done < <(field "$tag" configPaths)
}

pull_dump() {
	local tag=$1 ip=$2 dir=$root/$1/.mirror meta row started finished last bytes
	local config var db routines
	local version sql_mode db_name tables myisam db_bytes triggers procs php
	meta=$(meta_file "$tag")
	if [ -f "$dir/dump.sql.gz" ] && [ -f "$meta" ]; then
		finished=$(jq -r '.dump.finished_epoch // 0' "$meta")
		if [ $(($(date +%s) - finished)) -lt $((max_age_h * 3600)) ]; then
			log "== $tag: dump from $(jq -r .dump.finished "$meta") is under ${max_age_h}h old; keeping it"
			return 0
		fi
	fi
	config=$(field "$tag" configFile)
	var=$(field "$tag" configVar)
	db=$(field "$tag" defaultDb)
	routines=$(field "$tag" routines)

	log "== $tag: database"
	row=$(remote "$ip" bash -s -- meta "$config" "$var" "$db" "$routines" <"$remote_db")
	# Fields are separated by \037, so an empty one (no routines) keeps its place.
	IFS=$'\037' read -r version sql_mode db_name tables myisam db_bytes triggers procs php <<<"$row"
	[[ "$tables" =~ ^[0-9]+$ ]] || die "$tag: unexpected answer from the server's meta query"
	log "MySQL $version, $db_name: $tables tables, $((db_bytes / 1048576)) MB, $triggers triggers, routines: ${procs:-none}; $php"

	started=$(now)
	remote "$ip" bash -s -- dump "$config" "$var" "$db" "$routines" <"$remote_db" >"$dir/dump.sql.gz.part"
	# A whole gzip stream ending in mysqldump's own last line, or it doesn't count.
	last=$(gzip -dc "$dir/dump.sql.gz.part" | tail -n 1)
	[[ "$last" == "-- Dump completed"* ]] || die "$tag: the dump is incomplete (last line: ${last:0:80})"
	mv "$dir/dump.sql.gz.part" "$dir/dump.sql.gz"
	finished=$(now)
	bytes=$(stat -c %s "$dir/dump.sql.gz")
	meta_update "$tag" \
		--arg tag "$tag" --arg version "$version" --arg sql_mode "$sql_mode" --arg db_name "$db_name" \
		--argjson tables "$tables" --argjson myisam "$myisam" --argjson db_bytes "$db_bytes" \
		--argjson triggers "$triggers" --arg procs "$procs" --arg routines "$routines" --arg php "$php" \
		--arg started "$started" --arg finished "$finished" --argjson epoch "$(date +%s)" \
		--argjson bytes "$bytes" '
		.tag = $tag | .db_name = $db_name | .source_mysql = $version | .sql_mode = $sql_mode
		| .tables = $tables | .myisam = $myisam | .db_bytes = $db_bytes | .triggers = $triggers
		| .procedures = ($procs | split(",") | map(select(. != "")))
		| .routines_dumped = ($routines == "yes") | .php = $php
		| .dump = {file: "dump.sql.gz", bytes: $bytes, started: $started, finished: $finished, finished_epoch: $epoch}
		| .pulled_at = $finished
		| .files = (.files // {state: "partial", unreadable: 0, bytes: {}})'
	log "$tag: dump.sql.gz is $((bytes / 1048576)) MB"
}

pull_files() {
	local tag=$1 ip=$2 path rc err complete=yes unreadable=0 denied other state bytes
	log "== $tag: files"
	meta_update "$tag" --arg now "$(now)" '.files = ((.files // {}) + {state: "partial", updated: $now})'
	err=$(mktemp)
	while IFS= read -r path; do
		log "-- $path"
		rc=0
		rsync_from "$ip" "$path/" "$tag" 2>"$err" || rc=$?
		cat "$err" >&2
		case $rc in
			0) ;;
			# 23: some files couldn't be read (the 244 www-data files in Cureum's user-files);
			# 24: files vanished while copying. Unreadable files are counted, not fatal.
			23 | 24)
				denied=$(grep -c 'Permission denied (13)' "$err" || true)
				other=$(grep '^rsync: ' "$err" | grep -vc -e 'Permission denied (13)' -e 'some files vanished' || true)
				unreadable=$((unreadable + denied))
				if [ "$other" -gt 0 ]; then complete=no; fi
				log "$path: $denied unreadable, $other other errors (rsync exit $rc)"
				;;
			*)
				rm -f "$err"
				die "$tag: copying $path failed (rsync exit $rc)"
				;;
		esac
		bytes=$({ du -sb "$root/$tag/$path" 2>/dev/null || echo 0; } | cut -f1)
		meta_update "$tag" --arg p "$path" --argjson b "$bytes" '.files.bytes[$p] = $b'
	done < <(field "$tag" filePaths)
	rm -f "$err"
	if [ "$complete" = yes ]; then state=complete; else state=partial; fi
	meta_update "$tag" --arg now "$(now)" --arg state "$state" --argjson n "$unreadable" \
		'.files.state = $state | .files.updated = $now | .files.unreadable = $n'
	log "$tag: files $state, $unreadable unreadable"
}

declare -A ips
for tag in "${tags[@]}"; do
	jq -e --arg t "$tag" 'has($t)' "$instances" >/dev/null || die "unknown instance $tag" 10
	ips[$tag]=$(server_ip "$tag")
	[ -n "${ips[$tag]}" ] || die "no server for $tag in the servers secret" 10
	mkdir -p "$root/$tag/.mirror"
done

# Log in once per server before anything else, through remote(), so a refused password stops
# the pull (exit 10) instead of failing inside rsync and being retried.
for tag in "${tags[@]}"; do
	remote "${ips[$tag]}" true </dev/null
	log "$tag: logged in to ${ips[$tag]}"
done

for phase in "${phases[@]}"; do
	for tag in "${tags[@]}"; do
		case $phase in
			config) pull_config "$tag" "${ips[$tag]}" ;;
			dump) pull_dump "$tag" "${ips[$tag]}" ;;
			files) pull_files "$tag" "${ips[$tag]}" ;;
			*) die "unknown phase $phase" 10 ;;
		esac
	done
done
log "Pull done: ${tags[*]} (${phases[*]})"
