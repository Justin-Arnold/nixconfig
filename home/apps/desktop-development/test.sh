set -euo pipefail
launcher=$1
audit=$2
export HOME="$PWD/home" XDG_RUNTIME_DIR="$PWD/run"
mkdir -p "$HOME"/{nixconfig/.git,code/demo/node_modules,.codex/sessions,.config/sops/age} "$XDG_RUNTIME_DIR"

# Simulate a Mac client with a different home. Run the actual remote command
# in zsh and make sure the project name never becomes shell syntax.
export DESKTOP_LOCAL=false DESKTOP_OPEN=echo
export remote="$PWD/desktop"
project="code/it's a project; touch unexpected"
mkdir -p "$remote/$project" "$remote/nixconfig" bin
printf '#!%s\n' "$BASH" > bin/ssh
cat >> bin/ssh <<'SSH'
set -eu
if [[ $1 == -t ]]; then shift; fi
[[ $1 == desktop && $# == 2 ]]
HOME="$remote" zsh -fc "$2"
SSH
printf '#!%s\n' "$BASH" > bin/codex
cat >> bin/codex <<'CODEX'
echo "$PWD:$*"
CODEX
chmod +x bin/*
export PATH="$PWD/bin:$PATH"
[[ $(bash "$launcher" "$project") == "$remote/$project:resume" ]]
[[ ! -e unexpected ]]
[[ $(bash "$launcher" --new) == "$remote/nixconfig:" ]]
[[ $(bash "$launcher") == *":resume --all" ]]
[[ $(bash "$launcher" --connect) == *'ssh/add?name=desktop' ]]
if bash "$launcher" missing; then exit 1; fi
[[ $(DESKTOP_LOCAL=true bash "$launcher" nixconfig) == "$HOME/nixconfig:resume" ]]

git init -q "local repo"
git -C "local repo" -c user.name=test -c user.email=test@example.org commit -qm local --allow-empty
touch "local repo/wip"
report=$(bash "$audit" "local repo")
[[ $report == *"working changes"* && $report == *"commits outside remote refs: 1"* ]]
[[ $report == *"no remote"* ]]
git -C "local repo" update-ref refs/remotes/origin/main HEAD
[[ $(bash "$audit" "local repo") != *"commits outside remote refs"* ]]

# Exercise encryption and restoration with a disposable key and SQLite DB.
age-keygen -o "$HOME/.config/sops/age/keys.txt"
echo unpushed > "$HOME/nixconfig/.git/HEAD"
echo unsaved > "$HOME/code/demo/wip"
echo skip > "$HOME/code/demo/node_modules/dep"
mkdir -p "$HOME/code/demo/local/app/database/data"
echo skip > "$HOME/code/demo/local/app/database/data/live"
echo skip > "$HOME/.codex/auth.json"
echo transcript > "$HOME/.codex/sessions/example.jsonl"
mkdir -p "$HOME/.claude/projects/-home-justin-nixconfig/memory" "$HOME/.claude/remote/run" "$HOME/.config/Claude/claude-code-sessions"
echo transcript > "$HOME/.claude/projects/-home-justin-nixconfig/example.jsonl"
echo memory > "$HOME/.claude/projects/-home-justin-nixconfig/memory/MEMORY.md"
echo session > "$HOME/.config/Claude/claude-code-sessions/example.json"
echo skip > "$HOME/.claude/.credentials.json"
echo skip > "$HOME/.claude/remote/run/token"
echo skip > "$HOME/.claude.json"
sqlite3 "$HOME/.codex/state_5.sqlite" 'create table t as select 42 as n'
desktop-snapshots backup
desktop-snapshots check --read-data
desktop-snapshots restore latest --target "$PWD/restored"
for file in nixconfig/.git/HEAD code/demo/wip .codex/sessions/example.jsonl \
  .claude/projects/-home-justin-nixconfig/{example.jsonl,memory/MEMORY.md} \
  .config/Claude/claude-code-sessions/example.json; do
  cmp "$HOME/$file" "$PWD/restored$HOME/$file"
done
[[ $(sqlite3 -readonly restored/codex-db/state_5.sqlite 'select n from t') == 42 ]]
[[ ! -e restored$HOME/.codex/auth.json ]]
for file in .claude/.credentials.json .claude/remote/run/token .claude.json; do
  [[ ! -e restored$HOME/$file ]]
done
[[ ! -e restored$HOME/code/demo/node_modules/dep ]]
[[ ! -e restored$HOME/code/demo/local/app/database/data/live ]]
[[ -z $(ls -A "$XDG_RUNTIME_DIR") ]]
mv "$HOME/.config/sops/age/keys.txt" key
if desktop-snapshots snapshots; then exit 1; fi
