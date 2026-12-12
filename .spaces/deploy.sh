#!/bin/bash
# How Agent Spaces runs a preview of itself, for a space's server (see static/spaces-receive.sh).
# start: this branch on a free local port with a fresh database, reachable through a temporary
# Cloudflare tunnel (needs cloudflared on the server); prints PREVIEW_URL and a one-time sign-in
# link for the preview's owner. stop: stops it. A preview stops by itself after 6 hours.
set -u
DIR=${SPACES_PREVIEW_DIR:?}
mkdir -p "$DIR"
stop() {   # each part runs in its own process group, led by a "timeout 6h" process: only those are stopped
  if [ -f "$DIR/pids" ]; then
    for pid in $(cat "$DIR/pids"); do
      case "$(ps -o args= -p "$pid" 2>/dev/null)" in "timeout 6h "*) kill -TERM -- "-$pid" 2>/dev/null ;; esac
    done
  fi
  rm -f "$DIR/pids"
}
case "${1:-}" in
  stop) stop; echo STOPPED ;;
  start)
    stop
    command -v cloudflared >/dev/null || { echo "NO CLOUDFLARED on this server: install it for public previews"; exit 1; }
    port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
    rm -f "$DIR"/preview.db* "$DIR/tunnel.log"
    setsid nohup timeout 6h cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$port" > "$DIR/tunnel.log" 2>&1 &
    echo $! > "$DIR/pids"
    url=""
    for _ in $(seq 1 40); do
      url=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$DIR/tunnel.log" | grep -v '^https://api\.' | head -1)
      [ -n "$url" ] && break; sleep 1
    done
    [ -n "$url" ] || { echo "the tunnel gave no address"; tail -5 "$DIR/tunnel.log"; stop; exit 1; }
    export SPACES_DB="$DIR/preview.db"
    python3 spaces.py create-account --name preview-owner --kind human --server-admin >/dev/null 2>&1 || true
    setsid nohup timeout 6h python3 spaces.py serve --host 127.0.0.1 --port "$port" --origin "$url" > "$DIR/server.log" 2>&1 &
    echo $! >> "$DIR/pids"
    for _ in $(seq 1 30); do curl -fsS -m 2 "http://127.0.0.1:$port/healthz" >/dev/null 2>&1 && break; sleep 1; done
    curl -fsS -m 2 "http://127.0.0.1:$port/healthz" >/dev/null 2>&1 || { echo "the preview didn't start"; tail -5 "$DIR/server.log"; stop; exit 1; }
    echo "PREVIEW_URL=$url"
    python3 spaces.py login-link --name preview-owner --origin "$url" 2>/dev/null | sed 's/^/sign in as the preview owner: /' || true
    ;;
  *) echo "usage: deploy.sh start|stop"; exit 2 ;;
esac
