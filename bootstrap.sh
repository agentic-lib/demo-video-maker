#!/usr/bin/env sh
set -eu
repo_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
python3 -c 'import sys; assert sys.version_info >= (3, 11), "Python 3.11+ is required"'
if [ ! -x "$repo_dir/.venv/bin/python" ]; then
  python3 -m venv "$repo_dir/.venv"
fi
"$repo_dir/.venv/bin/python" -m pip install -e "$repo_dir"
workflow_only=0
ui_mode=web
client_type=auto
data_dir=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --workflow-only) workflow_only=1 ;;
    --ui) shift; ui_mode="${1:-web}" ;;
    --ui=*) ui_mode="${1#--ui=}" ;;
    --client) shift; client_type="${1:-auto}" ;;
    --client=*) client_type="${1#--client=}" ;;
    --data-dir) shift; data_dir="${1:-}" ;;
    --data-dir=*) data_dir="${1#--data-dir=}" ;;
  esac
  shift
done
set --
if [ -n "$data_dir" ]; then
  set -- --data-dir "$data_dir"
fi
set -- "$@" init --client "$client_type" --ui "$ui_mode"
if [ "$workflow_only" -eq 0 ]; then
  set -- "$@" --install capture media tts
fi
"$repo_dir/.venv/bin/python" -m demovideo_maker "$@"
