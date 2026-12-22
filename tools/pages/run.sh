#!/bin/sh
# Starts MVD with made-up data in a new temporary folder, opens every page in a browser and
# stops it again. First: uv sync --locked; npm ci --ignore-scripts --prefix tools/pages.
#
#   tools/pages/run.sh [PORT]
set -eu
cd "$(dirname "$0")/../.."
port="${1:-8793}"
work="$(mktemp -d)"
uv run --frozen python tools/pages/serve.py "$work/mvd" "$port" >"$work/server.log" 2>&1 &
server=$!
stop() {
  kill "$server" 2>/dev/null || true
  wait "$server" 2>/dev/null || true
  rm -rf "$work"
}
trap stop EXIT
trap 'exit 130' INT TERM

tries=0
until curl -fsS -o /dev/null --max-time 5 "http://localhost:$port/" 2>/dev/null; do
  tries=$((tries + 1))
  if [ "$tries" -ge 60 ] || ! kill -0 "$server" 2>/dev/null; then
    echo "MVD did not start:" >&2
    tail -n 20 "$work/server.log" >&2
    exit 1
  fi
  sleep 1
done

if ! timeout 600 node tools/pages/walk.mjs "http://localhost:$port" "$work/mvd/state.json"; then
  echo "The end of the server's log (made-up data only):" >&2
  tail -n 20 "$work/server.log" >&2
  exit 1
fi
timeout 120 node tools/pages/voice.mjs "http://localhost:$port" "$work/mvd/state.json"
timeout 120 node tools/pages/tools.mjs "http://localhost:$port" "$work/mvd/state.json"
