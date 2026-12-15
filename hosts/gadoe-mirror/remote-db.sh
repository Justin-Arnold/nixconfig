# Run on a GaDOE server as sparklsalt, sent over ssh stdin by gadoe-mirror-pull:
#
#   ssh … bash -s -- <meta|dump> <config file> <CFG|CONST> <default db> <routines: yes|no> < remote-db.sh
#
# It reads the app's own database login from its config, the way the app does, and keeps the
# password in MYSQL_PWD on the server: it never leaves the server and is never printed.
#   meta  prints one tab-separated line: MySQL version, sql_mode, database, tables, MyISAM
#         tables, data+index bytes, triggers, routine names (comma-separated), `php -v`'s first line
#   dump  prints `mysqldump --single-transaction` of the database, gzipped
# Nothing on the server changes.
set -euo pipefail

action=$1 config=$2 var=$3 default_db=$4 routines=$5
cd /var/www/html

# shellcheck disable=SC2016 # PHP code, expanded by PHP
eval "$(php -r '
  error_reporting(0); $f = realpath($argv[1]);
  $CFG = new stdClass; $CONST = new stdClass;
  $_SERVER += ["SERVER_NAME" => "localhost", "HTTP_HOST" => "localhost", "REQUEST_URI" => "/"];
  chdir(dirname($f)); ob_start(); include $f; ob_end_clean();
  $c = $argv[2] === "CONST" ? $CONST : $CFG; $dsn = (string) ($c->pdo ?? "");
  $get = function ($k) use ($dsn) { return preg_match("/$k=([^;]+)/i", $dsn, $m) ? trim($m[1]) : ""; };
  foreach (["db" => $get("dbname"), "dbhost" => $get("host"), "dbport" => $get("port"),
            "dbuser" => $c->dbuser ?? "", "MYSQL_PWD" => $c->dbpass ?? ""] as $k => $v)
    echo $k, "=", escapeshellarg((string) $v), "\n";
' "$config" "$var" </dev/null)"
export MYSQL_PWD
db=${db:-$default_db}
[ -n "${dbuser:-}" ] || { echo "no dbuser in $config" >&2; exit 3; }
args=(-u "$dbuser")
[ -n "${dbhost:-}" ] && args+=(-h "$dbhost")
[ -n "${dbport:-}" ] && args+=(-P "$dbport")

case "$action" in
	meta)
		row=$(mysql "${args[@]}" -NBe "
			SELECT @@version, @@GLOBAL.sql_mode, DATABASE(),
			  (SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE()),
			  (SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() AND engine = 'MyISAM'),
			  (SELECT COALESCE(SUM(data_length + index_length), 0) FROM information_schema.tables WHERE table_schema = DATABASE()),
			  (SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema = DATABASE()),
			  (SELECT COALESCE(GROUP_CONCAT(routine_name ORDER BY routine_name), '') FROM information_schema.routines WHERE routine_schema = DATABASE())
		" "$db" </dev/null)
		php_version=$(php -v </dev/null | head -n 1)
		# \037 between fields, not tabs: the pull reads them with IFS, and an empty field (no
		# routines) would vanish between two tabs.
		printf '%s\037%s\n' "$(printf '%s' "$row" | tr '\t' '\037')" "$php_version"
		;;
	dump)
		flags=(--single-transaction --quick --no-tablespaces --triggers --events --set-gtid-purged=OFF --default-character-set=utf8mb4)
		# Cureum: dpuser can't read the procedures' bodies, and mysqldump --routines stops.
		[ "$routines" = yes ] && flags+=(--routines)
		nice -n 19 ionice -c3 mysqldump "${args[@]}" "${flags[@]}" "$db" </dev/null | gzip -1
		;;
	*)
		echo "unknown action $action" >&2
		exit 2
		;;
esac
