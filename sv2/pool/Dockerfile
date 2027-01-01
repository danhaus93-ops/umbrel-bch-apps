FROM rust:1.88-bookworm AS build
RUN apt-get update && apt-get install -y --no-install-recommends git capnproto libcapnp-dev pkg-config libssl-dev && rm -rf /var/lib/apt/lists/*
WORKDIR /src
# SRI sv2-apps v0.10.0 (2026-12-29). Since v0.9 the repo root is one Cargo
# workspace (pool, jd-server, jd-client, translator, integration tests).
RUN git clone https://github.com/stratum-mining/sv2-apps.git /src/sv2-apps \
    && cd /src/sv2-apps && git checkout e7f6e52c56c96d62fa1a6be75800e3db23ed53cb
COPY patches /patches
RUN cd /src/sv2-apps && git apply /patches/0001-vardiff-zero-floor.patch \
    && grep -q "LoneStrike patch" pool-apps/pool/src/lib/channel_manager/mining_message_handler.rs \
    && git apply /patches/0002-tunable-extranonce2.patch \
    && grep -q "fn client_search_space_bytes" pool-apps/pool/src/lib/channel_manager/mod.rs \
    && ! grep -rq "CLIENT_SEARCH_SPACE_BYTES" pool-apps/pool/src/ \
    && grep -qF 'valid share | downstream_id: {}, channel_id: {}, sequence_number: {}, share_hash: {}, share_work: {}' \
         pool-apps/pool/src/lib/channel_manager/mining_message_handler.rs \
    && git apply /patches/0004-log-downstream-address.patch \
    && grep -qF 'info!(downstream_id, ip = %socket_address.ip(), "LoneStrike: downstream address");' \
         pool-apps/pool/src/lib/channel_manager/mod.rs \
    && git apply /patches/0005-log-every-share.patch \
    && test "$(grep -cF 'valid share | downstream_id: {}, channel_id: {}, sequence_number: {}, share_hash: {}, share_work: {}' \
         pool-apps/pool/src/lib/channel_manager/mining_message_handler.rs)" = 4 \
    && git apply /patches/0006-one-payout.patch \
    && test "$(grep -c 'match lonestrike_payout_mode(user_identity)' \
         pool-apps/pool/src/lib/channel_manager/mining_message_handler.rs)" = 2 \
    && ! grep -rq "PayoutMode::try_from" pool-apps/pool/src/ \
    && git apply /patches/0008-one-run-per-process.patch \
    && grep -qF 'LoneStrike: this run is over' pool-apps/pool/src/lib/mod.rs \
    && git apply /patches/0009-log-nonce.patch \
    && test "$(grep -cF 'share_hash: {}, share_work: {}, nonce: {:08x}' \
         pool-apps/pool/src/lib/channel_manager/mining_message_handler.rs)" = 4
# ^ the LoneStrike Cash dashboard parses that share line (SV2_RE_SHARE): a new
#   SRI release that rewords it must fail here, not silently blind the dashboard.
#   0004 (1.5.6) logs each miner's IP with its downstream_id (SV2_RE_ADDR), so
#   the dashboard can read SV2 miners' own telemetry.
#   0005 (1.5.20) writes that share line for every accepted share: the one that
#   completes a batch of ten, on a standard or an extended channel, had none.
#   0006 (1.5.49): a block pays the address set in the app, also when the
#   miner's name is a Bitcoin address left over from before. The checks fail
#   the build if a new release reads the name for a payout anywhere else.
#   0008 (1.5.49): the pool ends when it loses the bridge, as before 0.10, and
#   the entrypoint starts it again: the dashboard goes by that line.
#   0009 (1.5.57): the nonce at the end of that share line. It tells which chip
#   of an Antminer found the share (LoneStrike's page for an S19 XP).
# 0003 patches a crates.io dependency, channels_sv2 10.0.0 (share validation):
# take the exact source cargo resolved for this tree, patch it, and point the
# workspace at it with [patch.crates-io]. The checks fail the build if the
# patch is not what the pool compiles against. 1.4.82: a job also keeps the
# easiest target offered since it was sent (lonestrike_note_target_change),
# so a difficulty lowered and raised again mid-job no longer rejects the
# shares found in between.
# 0007 (1.5.49) does the same with binary_sv2 9.0.0: a miner's name may have any
# letters, not only plain English ones.
RUN cd /src/sv2-apps && cargo fetch \
    && src=$(find "$CARGO_HOME/registry/src" -maxdepth 2 -type d -name 'channels_sv2-10.0.0' | head -1) \
    && test -n "$src" && cp -r "$src" /src/channels_sv2 \
    && cd /src/channels_sv2 && git apply /patches/0003-channels-sv2-retarget-grace.patch \
    && grep -q "LoneStrike patch (retarget grace)" src/server/extended.rs \
    && grep -q "LoneStrike patch (retarget grace)" src/server/standard.rs \
    && grep -q "fn lonestrike_note_target_change" src/server/extended.rs \
    && grep -q "fn lonestrike_note_target_change" src/server/standard.rs \
    && src=$(find "$CARGO_HOME/registry/src" -maxdepth 2 -type d -name 'binary_sv2-9.0.0' | head -1) \
    && test -n "$src" && cp -r "$src" /src/binary_sv2 \
    && cd /src/binary_sv2 && git apply /patches/0007-binary-sv2-any-name.patch \
    && grep -q "LoneStrike patch (any name)" src/datatypes/non_copy_data_types/str0255.rs \
    && printf '\n[patch.crates-io]\nchannels_sv2 = { path = "/src/channels_sv2" }\nbinary_sv2 = { path = "/src/binary_sv2" }\n' >> /src/sv2-apps/Cargo.toml \
    && cd /src/sv2-apps && cargo tree -p pool_sv2 -i channels_sv2 --prefix none | grep -q "(/src/channels_sv2)" \
    && cargo tree -p pool_sv2 -i binary_sv2 --prefix none | grep -q "(/src/binary_sv2)"
COPY noise-tp-shim /src/sv2-apps/noise-tp-shim
COPY sri-keygen /src/sv2-apps/sri-keygen
RUN cd /src/sv2-apps && cargo build --release -p pool_sv2
# SRI's own tool (0.10): issues the certificate the pool shows its miners. The
# entrypoint runs it with this install's authority key.
RUN cd /src/sv2-apps && cargo build --release -p stratum-apps --features cli --bin sv2-certificate
RUN cd /src/sv2-apps/noise-tp-shim && cargo build --release
RUN cd /src/sv2-apps/sri-keygen && cargo build --release

# ---- test kit (CI only: `docker build --target testkit`) ---------------------
# SRI's CPU mining device (standard channels) and translator (SV1 miners on an
# extended channel), from the same tree, for tests/sv2-pool. Not part of the
# image the app runs; the release build never builds this stage.
FROM build AS testkit
RUN cd /src/sv2-apps && cargo build --release -p integration_tests_sv2 -p translator_sv2 --bin mining_device --bin translator_sv2 \
    && cp target/release/mining_device target/release/translator_sv2 /usr/local/bin/

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/sv2-apps/target/release/pool_sv2 /usr/local/bin/
COPY --from=build /src/sv2-apps/target/release/sv2-certificate /usr/local/bin/
COPY --from=build /src/sv2-apps/noise-tp-shim/target/release/noise-tp-shim /usr/local/bin/
COPY --from=build /src/sv2-apps/sri-keygen/target/release/sri-keygen /usr/local/bin/
COPY sv2-helpers/addr_to_script.py /usr/local/bin/addr_to_script.py
COPY sv2-helpers/entrypoint.sh /entrypoint.sh
COPY sv2-helpers/pool-config.template.toml /app/pool-config.template.toml
RUN chmod +x /entrypoint.sh /usr/local/bin/pool_sv2 /usr/local/bin/noise-tp-shim /usr/local/bin/sri-keygen /usr/local/bin/sv2-certificate && mkdir -p /data
EXPOSE 33333 9090
ENTRYPOINT ["/entrypoint.sh"]
