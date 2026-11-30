# beets' real import pipeline with the qualitywins plugin, offline: tracks
# are generated with ffmpeg and imported as-is (-A), so no MusicBrainz
# lookups happen. Run by check.nix with beet and ffmpeg on PATH:
#
#   sh pipeline-test.sh /path/to/qualitywins.py
set -eu
plugin=$1
root=$(mktemp -d)
lib=$root/library
replaced=$root/replaced
decisions=$root/decisions.jsonl
mkdir -p "$lib" "$root/plugins" "$root/in"
cp "$plugin" "$root/plugins/qualitywins.py"

cat >"$root/config.yaml" <<EOF
directory: $lib
library: $root/library.db
pluginpath: [$root/plugins]
plugins: [qualitywins]
import:
  move: yes
  write: no
  quiet: yes
  autotag: no
  incremental: no
  resume: no
  duplicate_action: upgrade
  duplicate_keys:
    album: qw_albumkey
    item: qw_itemkey
  log: $root/import.log
paths:
  default: \$albumartist/\$album/\$track. \$title
  singleton: \$artist/Singles/\$title
qualitywins:
  replaced: $replaced
  decisions: $decisions
EOF

# track DIR FILE ARTIST ALBUM TRACKNO TITLE CODEC-ARGS...
track() {
  dir=$1 file=$2 artist=$3 album=$4 n=$5 title=$6
  shift 6
  mkdir -p "$dir"
  ffmpeg -loglevel error -f lavfi -i "sine=frequency=$((300 + n * 50)):duration=2" \
    -metadata artist="$artist" -metadata album_artist="$artist" -metadata album="$album" \
    -metadata track="$n" -metadata title="$title" "$@" "$dir/$file"
}
beet() { command beet -c "$root/config.yaml" "$@"; }
fail() { echo "FAIL: $*"; cat "$root/import.log" "$decisions" 2>/dev/null; exit 1; }
count() { beet ls "$@" | wc -l; }

# 1. The library has an album as low-bitrate MP3.
track "$root/in/a1" 1.mp3 "The Police" "Synchronicity" 1 "Synchronicity I" -b:a 96k
track "$root/in/a1" 2.mp3 "The Police" "Synchronicity" 2 "Walking in Your Footsteps" -b:a 96k
beet import -q "$root/in/a1"
[ "$(count)" = 2 ] || fail "the MP3 album wasn't imported"

# 2. The same album comes in as FLAC, spelled a little differently: the
#    FLAC copies win, and the MP3s are kept in replaced/, not deleted.
track "$root/in/a2" 01.flac "Police" "Synchronicity (Remastered)" 1 "Synchronicity I (2003 Remaster)"
track "$root/in/a2" 02.flac "Police" "Synchronicity (Remastered)" 2 "Walking In Your Footsteps"
beet import -q "$root/in/a2"
[ "$(count)" = 2 ] || fail "after the upgrade the library should still have 2 tracks, has $(count)"
[ "$(count format:FLAC)" = 2 ] || fail "the FLAC copies should have replaced the MP3s"
[ "$(find "$replaced" -name '*.mp3' | wc -l)" = 2 ] || fail "both MP3s should be kept in replaced/"
[ "$(find "$lib" -name '*.mp3' | wc -l)" = 0 ] || fail "no MP3 should be left in the library"

# 3. A worse copy of an album track arrives as a single: it's skipped and
#    left where it was.
track "$root/in/s1" crazy.mp3 "The Police" "Whatever" 1 "Walking in Your Footsteps" -b:a 96k
beet import -q -s "$root/in/s1"
[ -f "$root/in/s1/crazy.mp3" ] || fail "the single that's on an album should stay in the work folder"
grep -q '"action": "skipped"' "$decisions" || fail "the skip should be in the decisions"

# 4. A new single lands in Singles/; then its album arrives as FLAC and
#    takes its place, and the single is kept in replaced/.
track "$root/in/s2" roxanne.mp3 "The Police" "" 1 "Roxanne" -b:a 128k
beet import -q -s "$root/in/s2"
[ -f "$lib/The Police/Singles/Roxanne.mp3" ] || fail "the single should be in Singles/"
track "$root/in/a3" 1.flac "The Police" "Outlandos d'Amour" 1 "Roxanne"
beet import -q "$root/in/a3"
[ ! -e "$lib/The Police/Singles/Roxanne.mp3" ] || fail "the album should have taken the single's place"
find "$replaced" -name 'Roxanne*.mp3' | grep -q . || fail "the single should be kept in replaced/"
[ "$(count title:Roxanne)" = 1 ] || fail "Roxanne should be in the library once"

# 5. A worse copy of a whole album is declined by beets' upgrade and stays
#    put. beets logs a declined upgrade as duplicate-keep, and music-ingest
#    counts both duplicate-keep and duplicate-skip leftovers as skipped.
track "$root/in/a4" 1.mp3 "The Police" "Outlandos d'Amour" 1 "Roxanne" -b:a 64k
beet import -q "$root/in/a4"
[ -f "$root/in/a4/1.mp3" ] || fail "the worse album copy should stay in the work folder"
grep -q "^duplicate-\(keep\|skip\) $root/in/a4" "$root/import.log" || fail "beets should log the duplicate"
[ "$(count title:Roxanne format:FLAC)" = 1 ] && [ "$(count title:Roxanne)" = 1 ] \
  || fail "the FLAC Roxanne should still be the only one"

echo "pipeline: all passed"
