#!/usr/bin/env bash
# Start the dashboard images the store apps pin and check each one answers.
# Used before pins are committed (publish-digests.yml) and on every check of
# the pins (verify-pins.yml), so a dashboard build that cannot boot is never
# what users install. No configuration is passed: both dashboards must come
# up on their own and answer before they find the node or the pool.
set -euo pipefail
cd "$(dirname "$0")/.."

pinned() { grep -oE "image: *$1:[^ ]+" "$2" | head -1 | sed 's/^image: *//'; }
MIN_NODE=24.24.0

smoke() {
  local img="$1" path="$2" port=3999 name="smoke-$RANDOM"
  docker run -d --name "$name" -p "$port:3000" "$img" > /dev/null
  for _ in $(seq 1 40); do
    if curl -fsS -o /dev/null "http://127.0.0.1:$port$path"; then
      local v
      v=$(docker exec "$name" node --version)
      docker rm -f "$name" > /dev/null
      # never older than Node.js 24.24.0, the December 9 2026 security release
      if [ "$(printf '%s\n%s\n' "v$MIN_NODE" "$v" | sort -V | head -1)" != "v$MIN_NODE" ]; then
        echo "FAIL $img answers $path but runs node $v, older than $MIN_NODE"
        return 1
      fi
      echo "ok   $img answers $path ($v)"
      return 0
    fi
    sleep 1
  done
  echo "FAIL $img did not answer $path"
  docker logs "$name" 2>&1 | tail -40
  docker rm -f "$name" > /dev/null
  return 1
}

smoke "$(pinned ghcr.io/danhaus93-ops/bchn-dashboard sslabs-bitcoin-cash-node/docker-compose.yml)" /healthz
smoke "$(pinned ghcr.io/danhaus93-ops/solostrike-cash-dashboard sslabs-solostrike-cash/docker-compose.yml)" /
