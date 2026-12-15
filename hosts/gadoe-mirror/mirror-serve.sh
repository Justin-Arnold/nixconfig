# mirror-serve: the forced command of mirror-read's one key (serve.nix). cglt-previews'
# snapshot.sh (dump_auth: mirror) may only read under $MIRROR_ROOT, with these commands:
#
#   rsync --server --sender …          read-only rsync, through rrsync -ro
#   test -d '<path>'                   does a folder exist
#   du -sb '<path>'                    its size
#   cat '<root>/<tag>/.mirror/dump.sql.gz' or '…/.mirror/meta.json'
#
# snapshot.sh sends absolute paths. rrsync takes paths relative to its folder (a leading / means
# that folder), so the root is cut from them before rrsync sees them. Anything else is refused,
# and logged.
set -euo pipefail

root=${MIRROR_ROOT:?}
cmd=${SSH_ORIGINAL_COMMAND:-}

refuse() {
	logger -t mirror-serve -- "refused: ${cmd:0:200}"
	echo "mirror-serve: refused: $1" >&2
	exit 2
}

# path <quoted command argument>: the path, if it's one plain path under the root.
path_ok() {
	local p=$1
	[[ "$p" =~ ^${root}/[a-z0-9-]+(/[A-Za-z0-9._@+-]+)*/?$ ]] || return 1
	[[ "/$p/" != */../* && "/$p/" != */./* ]]
}

case "$cmd" in
	"rsync --server --sender "*)
		# rsync --server never sees a shell here, so a space can only separate arguments.
		export SSH_ORIGINAL_COMMAND=${cmd// ${root}\// \/}
		exec rrsync -ro "$root"
		;;
	"test -d '"*"'")
		p=${cmd#"test -d '"}
		p=${p%"'"}
		path_ok "$p" || refuse "test -d outside $root"
		exec test -d "$p"
		;;
	"du -sb '"*"'")
		p=${cmd#"du -sb '"}
		p=${p%"'"}
		path_ok "$p" || refuse "du outside $root"
		exec du -sb -- "$p"
		;;
	"cat '"*"'")
		p=${cmd#"cat '"}
		p=${p%"'"}
		[[ "$p" =~ ^${root}/[a-z0-9-]+/\.mirror/(dump\.sql\.gz|meta\.json)$ ]] || refuse "cat of anything but a dump or meta.json"
		exec cat -- "$p"
		;;
	*)
		refuse "unknown command"
		;;
esac
