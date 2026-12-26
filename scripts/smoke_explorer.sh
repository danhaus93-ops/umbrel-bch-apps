#!/usr/bin/env bash
# Start the Explorer's backend and front end the way sslabs-bch-explorer's
# compose file runs them, against a throwaway MariaDB and with no node or
# Fulcrum to find, and check they come up: the backend migrates its database
# and serves its API, the front end serves the explorer and passes /api/ on to
# the backend. Used on pull requests (build-explorer.yml), for the images built
# there and, as a baseline, for the images the store app pins now.
#
#   scripts/smoke_explorer.sh BACKEND_IMAGE FRONTEND_IMAGE [MIN_NODE]
#
# MIN_NODE (e.g. 24.24.0): the backend must run that Node or newer.
set -euo pipefail
cd "$(dirname "$0")/.."

BACKEND=$1
FRONTEND=$2
MIN_NODE=${3:-}
DB_IMAGE=$(grep -m1 -oE 'mariadb:[^ ]+@sha256:[0-9a-f]{64}' sslabs-bch-explorer/docker-compose.yml)
NET="explorer-smoke-$$"
API="exp-api-$$"
WEB="exp-web-$$"
DB="exp-db-$$"
POOLS="exp-pools-$$"

cleanup() {
  docker rm -f "$API" "$WEB" "$DB" "$POOLS" > /dev/null 2>&1 || true
  docker network rm "$NET" > /dev/null 2>&1 || true
}
trap cleanup EXIT

fail() {
  echo "FAIL $*"
  echo "--- backend log (last 60 lines)"; docker logs "$API" 2>&1 | tail -60 || true
  echo "--- front end log (last 20 lines)"; docker logs "$WEB" 2>&1 | tail -20 || true
  exit 1
}

echo "backend  $BACKEND"
echo "frontend $FRONTEND"
echo "database $DB_IMAGE"

v=$(docker run --rm --entrypoint node "$BACKEND" --version)
if [ -n "$MIN_NODE" ] && [ "$(printf '%s\n%s\n' "v$MIN_NODE" "$v" | sort -V | head -1)" != "v$MIN_NODE" ]; then
  fail "the backend runs node $v, older than $MIN_NODE"
fi
echo "ok   the backend runs node $v${MIN_NODE:+ (at least $MIN_NODE)}"

docker network create "$NET" > /dev/null
docker run -d --name "$DB" --network "$NET" \
  -e MYSQL_DATABASE=explorer -e MYSQL_USER=explorer -e MYSQL_PASSWORD=smoke -e MYSQL_ROOT_PASSWORD=smokeroot \
  "$DB_IMAGE" > /dev/null

# The backend reads the mining-pool list at start-up (the compose file points
# it at this repo on GitHub, whose API rate-limits shared CI machines): a
# stand-in serves this checkout's pools-v2.json and a GitHub-style tree for it.
sha=$(git hash-object pools-v2.json 2>/dev/null || sha1sum pools-v2.json | cut -d' ' -f1)
docker run -d --name "$POOLS" --network "$NET" --user 1000:1000 \
  -v "$PWD/pools-v2.json:/srv/pools-v2.json:ro" -e SHA="$sha" --entrypoint node "$BACKEND" -e '
    const http = require("http"), fs = require("fs");
    http.createServer((q, r) => {
      r.setHeader("content-type", "application/json");
      if (q.url.startsWith("/tree")) r.end(JSON.stringify({ tree: [{ path: "pools-v2.json", sha: process.env.SHA }] }));
      else if (q.url.startsWith("/pools-v2.json")) r.end(fs.readFileSync("/srv/pools-v2.json"));
      else { r.statusCode = 404; r.end("{}"); }
    }).listen(8080);' > /dev/null

# The settings the compose file gives the backend, with the node and Fulcrum
# pointed at names that don't exist: it must come up without them.
docker run -d --name "$API" --network "$NET" --user 1000:1000 \
  -e EXPLORER_BACKEND=electrum -e EXPLORER_NETWORK=mainnet -e EXPLORER_OFFICIAL=false \
  -e EXPLORER_POOLS_SOURCE=github \
  -e EXPLORER_POOLS_JSON_URL="http://$POOLS:8080/pools-v2.json" \
  -e EXPLORER_POOLS_JSON_TREE_URL="http://$POOLS:8080/tree" \
  -e EXPLORER_INDEXING_BLOCKS_AMOUNT=11000 -e EXPLORER_USE_SECOND_NODE_FOR_MINFEE=false \
  -e CORE_RPC_HOST=no-node-here -e CORE_RPC_PORT=8332 -e CORE_RPC_USERNAME=smoke -e CORE_RPC_PASSWORD=smoke \
  -e ELECTRUM_HOST=no-fulcrum-here -e ELECTRUM_PORT=50021 -e ELECTRUM_TLS_ENABLED=false \
  -e DATABASE_ENABLED=true -e DATABASE_HOST="$DB" -e DATABASE_DATABASE=explorer \
  -e DATABASE_USERNAME=explorer -e DATABASE_PASSWORD=smoke \
  -e STATISTICS_ENABLED=true \
  "$BACKEND" ./wait-for-it.sh "$DB:3306" --timeout=180 --strict -- ./start.sh > /dev/null

up=0
for _ in $(seq 1 300); do
  [ "$(docker inspect -f '{{.State.Running}}' "$API" 2>/dev/null)" = true ] || fail "the backend stopped before it served its API"
  logs=$(docker logs "$API" 2>&1 || true)
  case "$logs" in *'Mempool Server is running on port 8999'*) up=1; break ;; esac
  sleep 1
done
[ "$up" = 1 ] || fail "the backend did not start serving its API within 5 minutes"
info=$(docker exec "$API" node -e "fetch('http://127.0.0.1:8999/api/v1/backend-info').then(r=>{if(!r.ok)process.exit(2);return r.text()}).then(t=>{console.log(t)}).catch(()=>process.exit(3))") \
  || fail "the backend's /api/v1/backend-info did not answer"
case "$info" in *'"version"'*) ;; *) fail "unexpected backend-info: ${info:0:200}" ;; esac
echo "ok   the backend migrated its database and serves /api/v1/backend-info"

docker run -d --name "$WEB" --network "$NET" --user 1000:1000 \
  -e FRONTEND_HTTP_PORT=8080 -e BACKEND_MAINNET_HTTP_HOST="$API" -e BACKEND_MAINNET_HTTP_PORT=8999 \
  -e MAINNET_ENABLED=true \
  "$FRONTEND" ./wait-for "$DB:3306" --timeout=120 -- nginx -g 'daemon off;' > /dev/null
page=''
for _ in $(seq 1 60); do
  page=$(docker exec "$WEB" wget -qO- http://127.0.0.1:8080/ 2>/dev/null || true)
  [ -n "$page" ] && break
  sleep 1
done
case "$page" in *'<app-root'*|*'<html'*) ;; *) fail "the front end did not serve the explorer page" ;; esac
echo "ok   the front end serves the explorer page"
proxied=$(docker exec "$WEB" wget -qO- http://127.0.0.1:8080/api/v1/backend-info 2>/dev/null || true)
case "$proxied" in *'"version"'*) ;; *) fail "the front end did not pass /api/v1/backend-info on to the backend" ;; esac
echo "ok   the front end passes /api/ on to the backend"
