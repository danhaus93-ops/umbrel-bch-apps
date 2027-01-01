#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python3 gen_logs.py fixtures
node run_tests.js
# SV2 hashrate from the pool's work counter, against simulated miners whose
# delivered work is known: one miner, a churning rental fleet, the API down,
# a dashboard restart (1.4.79).
node test_sv2_hashrate.js
# 1.5.10: a miner back on a restarted pool (its connection and channel ids
# reused, its share numbers starting over) is on the Crew, mining -- not shown
# offline until its new numbers pass the old ones.
node test_sv2_pool_restart.js
# 1.5.18: a poll of the pool's API still out when the pool restarted does not
# bring the old pool's channels back (names and counts on the reused ids)
node test_sv2_api_restart_race.js
# 1.5.11: whole lines only (a line the pool is part-way through writing waits
# for the next pass), the 2-minute sweep spares a channel opened seconds ago,
# and reading the log again counts nothing twice nor the last session's lines
node test_sv2_log_reading.js
# 1.5.33: the best share and the work of the week, for the race on Pulse: from Monday to
# Monday, over a restart, a block's share included
node test_sv2_week.js
# 1.5.11: the SV1 pool's log is read where asicseer writes it (asicseer-pool.log):
# its own effort for each SV1 block, at most the log's last 4 MB
node test_sv1_pool_log.js
# 18 shares a minute as the SV2 default, and the one-time move up from 6.
node test_spm_default.js
# The geo table is baked into the dashboard image at docker build. Build it
# here too, so test_geo_lookup checks the real DB-IP data rather than a fixture.
# CI-only: the Umbrel host has no node (see HANDOFF 2.4).
if [ ! -f ../../dashboard/geo/geo.bin ]; then
  (cd ../../dashboard/geo \
    && npm install --no-save --no-audit --no-fund --silent world-atlas@2 topojson-client i18n-iso-countries \
    && node build-geo.js geo.bin)
fi
node test_geo_lookup.js
node test_globe_frame.js
node test_peer_disconnect.js
node test_tor_apply_label.js
node test_peer_row_stability.js
node test_sv2_saved_vs_active.js
# GHSA-m3p8-h8vg-ffp2: miner-supplied text must never be parsed as HTML, and
# no settings route may work without the app password. test_write_auth boots
# the real dashboard server, so it needs express (CI-only, like geo above).
node test_safe_rendering.js
if [ ! -d ../../sslabs-solostrike-cash/dashboard/node_modules/express ]; then
  (cd ../../sslabs-solostrike-cash/dashboard \
    && npm install --no-save --no-audit --no-fund --silent)
fi
node test_write_auth.js
# 1.5.11: the SV2 Crew through restarts, reconnects and resets, on the real
# engine against a fake pool (its log and API) and node: a count reset holds
# only its own channels, the pool API's answer from before a restart is never
# put on the next miner, a refused block is not a found one, a lost one is
# orphaned. Runs its cases side by side (~1 minute).
node test_sv2_lifecycle.js
# The found-block scanner on a pruned node (29.1.42's Pruned mode) and on a
# node still syncing: never stuck on a deleted block, never starting years back.
node test_cash_pruned_scan.js
# Same two guarantees for the Bitcoin Cash Node dashboard: coinbase miner tags
# and peer text render as text, and every node setting needs the app password.
node test_node_safe_rendering.js
if [ ! -d ../../dashboard/node_modules/express ]; then
  (cd ../../dashboard && npm install --no-save --no-audit --no-fund --silent)
fi
node test_node_write_auth.js
# "Keep onion peers connected" survives an app update, a node restart and a
# dashboard restart (it used to go dead for ~80 minutes after each).
node test_onion_pin_restart.js

python3 test_frame_bounds.py
# The bridge's consensus core, incl. salted templates (no duplicate SV2 jobs, issue #1).
python3 ../../sv2/bridge/bch_tp_core.py
python3 test_bridge_submit.py
python3 test_bridge_refresh_tip.py
# 1.5.10: each new block reaches the pool once (ZMQ hashblock read in RPC order)
python3 test_bridge_zmq_tip.py
# 1.5.11: one push at a time, and never back onto the block before
python3 test_bridge_push_order.py
# 1.5.41: the bridge keeps each transaction once, however many of its templates it is in
python3 test_bridge_memory.py
python3 test_rpc_login_fallback.py
python3 test_pool_signature.py
python3 test_extranonce2.py
# 1.5.49: the certificate the SV2 pool shows its miners: made with the install's
# own key at the start, and again every day
python3 test_sv2_certificate.py
# 1.5.57: what is saved for the SV2 pool counts within seconds: another payout
# address, its other settings, switched off and on again
python3 test_sv2_settings_apply.py
python3 test_addr_to_script.py
python3 test_unified_workers.py
# 1.5.11: the SV1 pool's supervisor rotates the pool's log, and its reset after
# a block rewrites only the files the pool reads its bests back from
python3 test_pool_entrypoint.py
# 1.5.6: an SV2 miner's IP from the pool's log, for its telemetry
python3 test_sv2_miner_ip.py
python3 test_celebration.py
python3 ../bchn-dashboard/test_onion_seeds.py
python3 test_tor_health.py
python3 test_manifests.py
# Every image is pinned to one build (name:tag@sha256), own images in step with
# image-digests.json, and the node test runs those same pins.
python3 test_image_pins.py
# No published secret may guard anything another app can reach (RPC, Tor control, Explorer DB).
python3 test_app_secrets.py
# Containers are reached by names no other app can own (not bare service aliases).
python3 test_unique_hosts.py
# 1.5.15: LoneStrike Cash Dev on either Bitcoin Cash Node (the App Store's, or
# LoneStrike Labs' 29.1.49+ standing in for it), its exports sourced the way
# umbrelOS sources them, and ports that leave room for the App Store's Cash.
python3 test_either_node.py
