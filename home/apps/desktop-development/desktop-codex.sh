usage() {
  echo "Usage: desktop-codex [--new | --check] [folder relative to the desktop home]"
  echo "       desktop-codex --connect"
  echo "Resume any desktop thread, or filter by folder. --new and --check default to nixconfig."
}

mode=resume
case ${1:-} in
  --help|-h) usage; exit 0 ;;
  --new|--check|--connect) mode=${1#--}; shift ;;
esac
if (( $# > 1 )) || [[ ${1:-} = [-/]* ]] || [[ $mode = connect && $# != 0 ]]; then
  usage >&2
  exit 2
fi

# The command and folder cross an SSH shell boundary. Only the folder is
# user input. Quote it once for the desktop's shell, including spaces.
folder=${1:-nixconfig}
printf -v quoted '%q' "$folder"
command="cd -- \"\$HOME\"/$quoted && "
case $mode in
  connect)
    if [[ $DESKTOP_LOCAL = true ]]; then
      echo "Already on the desktop. Open the local project here."
      exit 0
    fi
    echo "Enable desktop in Connections > SSH, then add the project folder on the desktop."
    exec "$DESKTOP_OPEN" 'codex://settings/connections/ssh/add?name=desktop'
    ;;
  check)
    command+='hostname && pwd && git rev-parse --show-toplevel && codex --version && codex login status'
    ;;
  new) command+='exec codex' ;;
  resume)
    if (( $# == 0 )); then
      command='exec codex resume --all'
    else
      command+='exec codex resume'
    fi
    ;;
esac

if [[ $DESKTOP_LOCAL = true ]]; then
  exec bash -c "$command"
elif [[ $mode = check ]]; then
  exec ssh desktop "$command"
else
  exec ssh -t desktop "$command"
fi
