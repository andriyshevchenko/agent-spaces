#!/bin/sh
# Agent Spaces deploy receiver. A space runs this on your server over SSH, as the forced command of
# its key (restrict,command="$HOME/.spaces/receive" in ~/.ssh/authorized_keys), so the key can do
# nothing else. Commands (in SSH_ORIGINAL_COMMAND):
#   ping                     answer PONG
#   deploy NAME BRANCH       read a git bundle on stdin, check out BRANCH, run its .spaces/deploy.sh start
#   stop NAME                run the preview's .spaces/deploy.sh stop and remove it
#   stop-all SPACE           the same for every preview named SPACE-...
# Each preview lives in ~/.spaces/previews/NAME. The project's .spaces/deploy.sh does the rest and
# prints PREVIEW_URL=https://... when it is up.
set -u
umask 077
set -f   # the command words are never globbed
ROOT="$HOME/.spaces/previews"
mkdir -p "$ROOT"
set -- ${SSH_ORIGINAL_COMMAND:-}
cmd=${1:-}
name=${2:-}
branch=${3:-}
case "$name" in ''|*[!a-z0-9-]*) [ "$cmd" = ping ] || { echo "BAD NAME"; exit 2; } ;; esac
prefix="$name-"     # stop-all NAME: every preview of that space
[ ${#name} -le 60 ] || { echo "BAD NAME"; exit 2; }
dir="$ROOT/$name"

stop() {
  if [ -x "$dir/code/.spaces/deploy.sh" ]; then
    (cd "$dir/code" && SPACES_PREVIEW="$name" SPACES_PREVIEW_DIR="$dir" timeout 60 ./.spaces/deploy.sh stop) || true
  fi
}

case "$cmd" in
  ping)
    echo "PONG $(hostname)"; command -v git >/dev/null || echo "NO GIT"
    ;;
  deploy)
    case "$branch" in ''|-*|*[!A-Za-z0-9._/-]*) echo "BAD BRANCH"; exit 2 ;; esac
    command -v git >/dev/null || { echo "NO GIT on this server"; exit 3; }
    stop
    rm -rf "$dir/code" "$dir/code.bundle"; mkdir -p "$dir"
    head -c 500000000 > "$dir/code.bundle"
    # the bundle holds one commit as refs/spaces/deploy: it becomes BRANCH here
    if ! { git init -q "$dir/code" && git -C "$dir/code" fetch -q "$dir/code.bundle" refs/spaces/deploy \
           && git -C "$dir/code" checkout -q -B "$branch" FETCH_HEAD; }; then
      rm -rf "$dir"; echo "CLONE FAILED"; exit 4
    fi
    rm -f "$dir/code.bundle"
    [ -x "$dir/code/.spaces/deploy.sh" ] || { echo "NO DEPLOY SCRIPT: the repository has no executable .spaces/deploy.sh"; exit 5; }
    cd "$dir/code" && SPACES_PREVIEW="$name" SPACES_PREVIEW_DIR="$dir" timeout 600 ./.spaces/deploy.sh start
    ;;
  stop)
    stop; rm -rf "$dir"; echo STOPPED
    ;;
  stop-all)
    set +f
    for d in "$ROOT"/*/; do
      [ -d "$d" ] || continue
      name=$(basename "$d"); dir="$ROOT/$name"
      case "$name" in "$prefix"*) stop; rm -rf "$dir" ;; esac
    done
    echo STOPPED
    ;;
  *)
    echo "UNKNOWN COMMAND"; exit 2
    ;;
esac
