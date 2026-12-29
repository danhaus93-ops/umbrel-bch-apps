#!/bin/bash
# store_packages.sh DIR [BRANCH]: /tmp/store is Umbrel's App Store as it is now, /tmp/next the same with a change on top:
# the one in BRANCH of danhaus93-ops/umbrel-apps, or without a branch the ones in DIR/*.patch.
set -euo pipefail
patches=$(realpath -m "$1") branch=${2:-}
git clone -q --filter=blob:none https://github.com/getumbrel/umbrel-apps.git /tmp/store
git -C /tmp/store log -1 --format='the store: %h %cd'
cp -r /tmp/store /tmp/next
cd /tmp/next
git update-index -q --refresh   # the copy's files are new ones to git
git config user.name test
git config user.email test@localhost
if [ -n "$branch" ]; then
  git fetch -q https://github.com/danhaus93-ops/umbrel-apps.git "$branch"
  git merge -q --no-edit FETCH_HEAD
else
  git apply --index "$patches"/*.patch
  git commit -q -m next
fi
git diff --stat origin/master...HEAD
