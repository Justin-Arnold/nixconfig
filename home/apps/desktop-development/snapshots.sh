umask 077
state="$HOME/.local/state/desktop-snapshots"
export RESTIC_REPOSITORY="$state/repository"
unset RESTIC_PASSWORD RESTIC_PASSWORD_FILE RESTIC_REPOSITORY_FILE

case ${1:-} in
  snapshots|ls|diff|check|restore) exec restic "$@" ;;
  backup) ;;
  *) echo 'Usage: desktop-snapshots {backup|snapshots|ls|diff|check|restore} ...' >&2; exit 2 ;;
esac

mkdir -p "$state"
exec 9>"$state/lock"
flock -n 9 || { echo "Snapshot already running" >&2; exit 1; }

# A separate random Restic password, recoverable with the operator's existing
# age key. Never replace a lost password or silently start over on key rotation.
if [[ ! -e $state/password.age ]]; then
  if [[ -e $RESTIC_REPOSITORY ]]; then
    echo "Missing password.age for the existing repository" >&2
    exit 1
  fi
  recipient=$(age-keygen -y "$HOME/.config/sops/age/keys.txt")
  openssl rand -base64 32 | age -r "$recipient" -o "$state/password.age.tmp"
  mv "$state/password.age.tmp" "$state/password.age"
fi
if [[ ! -e $RESTIC_REPOSITORY ]]; then
  restic init
fi

# Include .git, untracked work, and linked worktrees. Use an allowlist for
# Codex, which keeps logins, live sockets and caches beside its transcripts.
codex="$HOME/.codex"
paths=("$HOME/nixconfig" "$HOME/code" "$codex/sessions")
for path in "$HOME/Projects" "$codex"/{archived_sessions,attachments,generated_images,history.jsonl,session_index.jsonl,turn-diff-snapshots,visualizations,worktrees}; do
  if [[ -e $path ]]; then paths+=("$path"); fi
done

# Claude Code's sessions from every computer end up here too: transcripts,
# memory, edit history and the app's list of Code sessions. Also an
# allowlist, so its login, ~/.claude.json and its backups, and the app's
# token in ~/.claude/remote stay out.
claude="$HOME/.claude"
for path in "$claude"/{projects,plans,file-history,uploads,history.jsonl} "$HOME/.config/Claude/claude-code-sessions"; do
  if [[ -e $path ]]; then paths+=("$path"); fi
done

# Keep plaintext staging private and short-lived. The relative path puts
# the consistent database copies under /codex-db in every snapshot.
stage=$(mktemp -d "${XDG_RUNTIME_DIR:?}/desktop-snapshots.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
cd "$stage"
mkdir codex-db
for db in "$codex"/{goals,memories,state,thread_history,turn_metadata}_*.sqlite; do
  [[ -f $db ]] || continue
  sqlite3 -readonly -cmd '.timeout 10000' "$db" ".backup 'codex-db/${db##*/}'"
done

# Cargo's target trees carry CACHEDIR.TAG. Leave out dependency trees,
# provisioning state and the live Docker database under a local dev checkout.
restic backup --group-by host --exclude-caches \
  --exclude node_modules --exclude .direnv --exclude .venv \
  --exclude "$HOME/nixconfig/.state" --exclude "$HOME/nixconfig/.aws" \
  --exclude "$HOME/code/**/local/*/database/data" \
  codex-db "${paths[@]}"
restic forget --group-by host --keep-last 12 --keep-daily 14 --keep-weekly 4 --prune
