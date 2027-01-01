#!/usr/bin/env bash
# Assembles the Explorer's build contexts, as docker/init.sh did (no melroy
# paths): run from bch-explorer/ by build-explorer.yml, for the images it
# builds and pushes on master and the ones it tests on pull requests.
set -euo pipefail
# backend: copy Dockerfile + start/wait/config template into the context
cp -r ./docker/backend/* ./backend/
# frontend: copy Dockerfile + entrypoint + wait-for, plus the nginx confs
cp ./docker/frontend/* ./frontend/
cp ./nginx.conf ./frontend/
cp ./nginx-explorer.conf ./frontend/
# rewrite nginx confs to use runtime placeholders (substituted by entrypoint.sh)
sed -i -e "s/127.0.0.1:80/0.0.0.0:__EXPLORER_FRONTEND_HTTP_PORT__/g" ./frontend/nginx.conf
sed -i -e "s/127.0.0.1/0.0.0.0/g" ./frontend/nginx.conf
sed -i -e "s/user nobody;//g" ./frontend/nginx.conf
sed -i -e "s!/etc/nginx/nginx-explorer.conf!/etc/nginx/conf.d/nginx-explorer.conf!g" ./frontend/nginx.conf
# 3.22.3: the backend by the name of its upstream (docker/frontend/explorer-api.conf), which looks its address up again
sed -i -e "s/127.0.0.1:8999/explorer_api/g" ./frontend/nginx-explorer.conf
sed -i -e 's!^\tserver {!\tinclude /etc/nginx/conf.d/explorer-api.conf;\n\n\tserver {!' ./frontend/nginx.conf
# and bchexplorer.cash only when somebody asks for it: nginx didn't start at all while that name couldn't be
# looked up (an Umbrel without internet)
sed -i -e 's!proxy_pass https://bchexplorer.cash;!set $explorer_services "https://bchexplorer.cash";\n        proxy_pass $explorer_services;!' ./frontend/nginx-explorer.conf
for want in "nginx.conf include /etc/nginx/conf.d/explorer-api.conf;" "nginx-explorer.conf proxy_pass http://explorer_api/api/v1/;" "nginx-explorer.conf proxy_pass \$explorer_services;"; do
  grep -qF "${want#* }" "./frontend/${want%% *}" || { echo "${want%% *} has no '${want#* }': has upstream changed it?" >&2; exit 1; }
done
if grep -nE "proxy_pass https?://(127|[a-z.]*bchexplorer)" ./frontend/nginx-explorer.conf; then echo "an address that is only looked up at the start" >&2; exit 1; fi
# Bundle mining-pool logos from the live GitHub mirror (melroy host is dead)
git clone --depth 1 https://github.com/BitcoinCash1/mining-pool-logos.git /tmp/pool-logos
mkdir -p ./frontend/src/resources/mining-pools
find /tmp/pool-logos -maxdepth 1 -type f -exec cp {} ./frontend/src/resources/mining-pools/ \;
echo "bundled $(ls ./frontend/src/resources/mining-pools | wc -l) pool logos"
