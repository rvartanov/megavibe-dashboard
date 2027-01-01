#!/bin/sh
# Starts MVD with made-up data in a new temporary folder, opens every page in a browser and
# stops it again. First: uv sync --locked; npm ci --ignore-scripts --prefix tools/pages.
#
#   tools/pages/run.sh [PORT]
#   PAGES_BROWSER=webkit tools/pages/run.sh [PORT]    # in the engine of Safari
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
until curl -fsS --cacert "$work/mvd/cert.pem" -o /dev/null --max-time 5 "https://localhost:$port/" 2>/dev/null; do
  tries=$((tries + 1))
  if [ "$tries" -ge 60 ] || ! kill -0 "$server" 2>/dev/null; then
    echo "MVD did not start:" >&2
    tail -n 20 "$work/server.log" >&2
    exit 1
  fi
  sleep 1
done

export NODE_EXTRA_CA_CERTS="$work/mvd/cert.pem"
check() {
  timeout "$1" node "tools/pages/$2" "https://localhost:$port" "$work/mvd/state.json"
}
# vault.mjs and agents.mjs early: erasing and removing take a sign-in of the last minutes. release.mjs last: it leaves another release in place.
if ! { check 60 oauth.mjs && check 60 services.mjs && check 60 modules.mjs && check 60 vault.mjs && check 60 agents.mjs && check 600 walk.mjs && check 60 models.mjs && check 60 muse.mjs && check 120 voice.mjs && check 120 tools.mjs && check 120 going.mjs && check 120 leaving.mjs && check 120 failing.mjs && check 120 messages.mjs && check 120 waiting.mjs && check 120 release.mjs; }; then
  echo "The end of the server's log (made-up data only):" >&2
  tail -n 20 "$work/server.log" >&2
  exit 1
fi
