#!/bin/sh
# Agent Spaces deploy receiver. A space runs this on your server over SSH, as the forced command of
# its key (restrict,command="HOME/.spaces/receive" in ~/.ssh/authorized_keys), so the key can do
# nothing else. Commands (in SSH_ORIGINAL_COMMAND):
#   ping                     answer PONG
#   deploy NAME BRANCH       read a git bundle on stdin, check out BRANCH, run its .spaces/deploy.sh start
#   stop NAME                run the preview's .spaces/deploy.sh stop and remove it
#   stop-all SPACE           the same for every preview named SPACE-...
# Each preview lives in ~/.spaces/previews/NAME. The project's .spaces/deploy.sh does the rest and
# prints PREVIEW_URL=https://... when it is up.
#
# Set-up, once, by the server's owner (the space shows the exact command):
#   sh spaces-receive.sh --install USER 'ssh-ed25519 KEY agent-spaces:SPACE'
# As root: makes USER if it doesn't exist (no sudo, no password), puts this receiver in its home and
# lets the space's key start it and nothing else. As USER itself: the same for itself. It refuses
# root and users with sudo: code from agents' branches runs as USER.
set -u
umask 077
set -f   # the command words are never globbed

if [ "${1:-}" = --install ]; then
  user=${2:-}; key=${3:-}
  case "$user" in ''|[!a-z_]*|*[!a-z0-9_-]*) echo "BAD USER: a Unix user name, like preview"; exit 2 ;; esac
  [ ${#user} -le 32 ] || { echo "BAD USER"; exit 2; }
  printf '%s\n' "$key" | grep -Eqx 'ssh-ed25519 [A-Za-z0-9+/]+=* agent-spaces:[A-Za-z0-9._-]+' || { echo "BAD KEY"; exit 2; }
  me=$(id -un)
  if [ "$(id -u)" = 0 ]; then
    # root only makes the user; everything in its home is done as the user itself, so a link planted
    # there (by code that ran as the user) can't lead root anywhere
    if ! id "$user" >/dev/null 2>&1; then
      if command -v useradd >/dev/null; then useradd -m -s /bin/sh "$user"; else adduser -D -s /bin/sh "$user"; fi || { echo "CAN'T MAKE $user"; exit 3; }
      usermod -p '*' "$user" 2>/dev/null || echo "$user:*" | chpasswd -e 2>/dev/null || true   # no password, but not locked for keys
    else
      echo "NOTE: $user already exists; code from agents' branches will run with everything $user can reach"
    fi
    if command -v sudo >/dev/null && sudo -n -l -U "$user" 2>/dev/null | grep -q "may run the following"; then
      echo "REFUSED: $user may use sudo; pick a user without it"; exit 2
    fi
    if [ -r /etc/doas.conf ] && grep -Eq "(^|[[:space:]])$user([[:space:]]|$)" /etc/doas.conf; then
      echo "REFUSED: $user is in /etc/doas.conf; pick a user without it"; exit 2
    fi
  elif [ "$me" != "$user" ]; then
    echo "Run this as root (or with sudo), or as $user itself"; exit 2
  fi
  [ "$(id -u "$user")" != 0 ] || { echo "REFUSED: $user is root; pick a user without sudo"; exit 2; }
  for g in $(id -Gn "$user"); do
    case "$g" in sudo|admin|wheel|root|docker|lxd|libvirt|incus|incus-admin|disk|kvm|shadow|adm) echo "REFUSED: $user is in group $g; pick a user without it"; exit 2 ;; esac
  done
  if [ "$(id -u)" = 0 ]; then
    copy=$(mktemp) && out=$(mktemp) && cat "$0" > "$copy" && chmod 644 "$copy" || exit 3
    # as the user, in a session of its own with no terminal: nothing running as the user can reach root's
    if command -v runuser >/dev/null; then runuser -u "$user" -- setsid -w sh "$copy" --install "$user" "$key" </dev/null >"$out" 2>&1
    else su -s /bin/sh "$user" -c 'setsid -w sh "$0" --install "$1" "$2"' "$copy" "$user" "$key" </dev/null >"$out" 2>&1; fi
    r=$?; cat "$out"; rm -f "$copy" "$out"; exit $r
  fi
  home=$(getent passwd "$user" 2>/dev/null | cut -d: -f6)
  [ -n "$home" ] || { echo "NO HOME for $user (getent can't find it)"; exit 3; }
  case "$home" in /*) ;; *) echo "NO HOME for $user"; exit 3 ;; esac
  case "$home" in *[!A-Za-z0-9/._-]*) echo "ODD HOME $home"; exit 3 ;; esac
  mkdir -p "$home/.spaces" "$home/.ssh" && cp "$0" "$home/.spaces/receive.new" && mv "$home/.spaces/receive.new" "$home/.spaces/receive" || exit 3
  ak="$home/.ssh/authorized_keys"
  line="restrict,command=\"$home/.spaces/receive\" $key"
  { touch "$ak" && { grep -qxF "$line" "$ak" || { { [ -z "$(tail -c1 "$ak")" ] || echo >> "$ak"; } && echo "$line" >> "$ak"; }; } &&
    chmod 700 "$home/.spaces" "$home/.ssh" "$home/.spaces/receive" && chmod 600 "$ak"; } ||
    { echo "FAILED: can't set up $home/.ssh for $user"; exit 3; }
  echo "OK: the space can now start previews as $user"
  exit 0
fi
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
