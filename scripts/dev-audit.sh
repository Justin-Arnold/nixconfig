#!/usr/bin/env bash
# Run on each machine before retiring a checkout. This never fetches, prints
# transcript text, or changes refs. Local commits can include squashed work.
set -euo pipefail
export GIT_OPTIONAL_LOCKS=0

echo "Local Codex transcripts (including archived):"
for dir in "$HOME/.codex/sessions" "$HOME/.codex/archived_sessions"; do
  if [[ -d $dir ]]; then
    printf '  %s: %s\n' "$dir" "$(find "$dir" -type f -name '*.jsonl' | wc -l)"
  fi
done

if (( $# == 0 )); then
  set -- "$HOME/nixconfig" "$HOME/code" "$HOME/Projects" "$HOME/.codex/worktrees"
  if [[ -d $HOME/Code && ! $HOME/Code -ef $HOME/code ]]; then set -- "$@" "$HOME/Code"; fi
fi

echo "Checkouts needing review, using the last fetched remote refs:"
for root in "$@"; do
  [[ -d $root ]] || continue
  find "$root" -name .git -print0 -prune -o \
    \( -name node_modules -o -name target -o -name .direnv -o -name .venv \
       -o -path '*/local/*/database/data' \) -prune |
    while IFS= read -r -d '' marker; do
      repo=${marker%/.git}
      changes=$(git -C "$repo" status --porcelain)
      # Branches and stashes are shared by linked worktrees. Count them
      # once at the main checkout. Still catch detached work in each tree.
      refs=()
      stashes=
      if [[ -d $marker ]]; then
        refs+=(--branches)
        stashes=$(git -C "$repo" stash list --format=%H)
      fi
      if git -C "$repo" rev-parse --verify -q HEAD >/dev/null; then refs+=(HEAD); fi
      commits=0
      if (( ${#refs[@]} )); then
        commits=$(git -C "$repo" rev-list --count "${refs[@]}" --not --remotes)
      fi
      reasons=()
      if [[ -n $changes ]]; then reasons+=("working changes"); fi
      if (( commits )); then reasons+=("commits outside remote refs: $commits"); fi
      if [[ -n $stashes ]]; then reasons+=("stashes"); fi
      if [[ -z $(git -C "$repo" remote) ]]; then reasons+=("no remote"); fi
      if (( ${#reasons[@]} )); then
        printf '  %s\n' "$repo"
        printf '    %s\n' "${reasons[@]}"
      fi
    done
done
