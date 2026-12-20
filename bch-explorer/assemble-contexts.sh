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
sed -i -e "s/127.0.0.1:8999/__EXPLORER_BACKEND_MAINNET_HTTP_HOST__:__EXPLORER_BACKEND_MAINNET_HTTP_PORT__/g" ./frontend/nginx-explorer.conf
# Bundle mining-pool logos from the live GitHub mirror (melroy host is dead)
git clone --depth 1 https://github.com/BitcoinCash1/mining-pool-logos.git /tmp/pool-logos
mkdir -p ./frontend/src/resources/mining-pools
find /tmp/pool-logos -maxdepth 1 -type f -exec cp {} ./frontend/src/resources/mining-pools/ \;
echo "bundled $(ls ./frontend/src/resources/mining-pools | wc -l) pool logos"
