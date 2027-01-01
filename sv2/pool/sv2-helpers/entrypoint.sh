#!/bin/sh
# LoneStrike Cash SV2 pool entrypoint: keygen-once, payout convert, config render, start.
set -e
DATA=/data
KEYDIR="$DATA/keys"
POOL_CFG="$DATA/pool-config.toml"
POOL_CFG_TEMPLATE=/app/pool-config.template.toml
mkdir -p "$KEYDIR"

if [ ! -f "$KEYDIR/authority.pub" ] || [ ! -f "$KEYDIR/authority.prv" ]; then
    echo "[entrypoint] first boot: generating unique authority keypair"
    OUT=$(/usr/local/bin/sri-keygen)
    echo "$OUT" | grep '^PUB=' | cut -d= -f2 > "$KEYDIR/authority.pub"
    echo "$OUT" | grep '^PRV=' | cut -d= -f2 > "$KEYDIR/authority.prv"
    chmod 600 "$KEYDIR/authority.prv"
    echo "[entrypoint] keypair generated"
else
    echo "[entrypoint] reusing existing keypair"
fi
PUB=$(cat "$KEYDIR/authority.pub")
PRV=$(cat "$KEYDIR/authority.prv")

# sv2-apps 0.10: the pool no longer signs a certificate for each connection
# with the authority key. It shows its miners, as the shim shows the pool, a
# static key with a certificate over it, both read from this file before every
# handshake. The file is made here, with the authority key this install has had
# since its first start: a miner keeps the pool key it was given. The
# certificate counts from a day back, for a miner whose clock is behind, to 30
# days ahead, and the loop below makes a new one every day, so it never runs
# out however long the pool runs.
STATIC_KEY="$KEYDIR/static.toml"
issue_certificate() {
    rm -f "$KEYDIR/static-new.toml"
    if SV2_AUTHORITY_SECRET_KEY="$PRV" /usr/local/bin/sv2-certificate issue-certificate \
            --valid-from "$(($(date +%s) - 86400))" --valid-for 2678400 \
            --toml "$KEYDIR/static-new.toml" > /dev/null \
            && mv "$KEYDIR/static-new.toml" "$STATIC_KEY"; then
        echo "[entrypoint] certificate issued, good for 30 days"
    else
        echo "[entrypoint] WARNING: no new certificate could be made; the last one stays"
    fi
}
issue_certificate

ADDR_FILE="$DATA/payout_address"
PAYOUT_ENV="${PAYOUT_ADDRESS:-}"
POOL_PID=/tmp/pool_sv2.pid
RUNS_WITH=/tmp/pool_sv2.settings

# What is set in the app, from the files the dashboard writes.
saved_address() {
    if [ -n "$PAYOUT_ENV" ]; then printf '%s' "$PAYOUT_ENV"
    elif [ -f "$ADDR_FILE" ]; then tr -d ' \n' < "$ADDR_FILE"
    fi
}
saved_settings() {
    printf '%s|%s|%s' "$(saved_address)" \
        "$(cat "$DATA/shares_per_minute" 2>/dev/null || true)" \
        "$(cat "$DATA/extranonce2_bytes" 2>/dev/null || true)"
}
# Is something else set than the pool runs with, and can it run with that? (No
# address is a yes, too: SV2 was switched off.)
changed() {
    if [ "$(saved_settings)" = "$(cat "$RUNS_WITH" 2>/dev/null || true)" ]; then return 1; fi
    A=$(saved_address)
    [ -z "$A" ] || python3 /usr/local/bin/addr_to_script.py "$A" > /dev/null 2>&1
}

# --- sig-derive-start (executed verbatim by tests/sv2-telemetry) ---
# Coinbase miner tag. SRI wraps this as /<pool_signature>/<miner_tag>/ and
# hard-fails channel bootstrap (CoinbaseTxPrefixError) if the wrapped tag
# exceeds 61 bytes -- that would stop ALL mining, so cap it here.
# Must stay in sync with the "/LoneStrike Cash/" tag in pools-v2.json, which
# the BCH Explorer uses to attribute blocks to us.
SIG_DEFAULT="LoneStrike Cash"
SIG="${POOL_SIGNATURE:-$SIG_DEFAULT}"
# strip anything that could break the sed render or the TOML string; SRI
# supplies the "/" delimiters itself, so slashes are not allowed here.
SIG=$(printf '%s' "$SIG" | tr -cd 'A-Za-z0-9 ._:+-')
SIG=$(printf '%s' "$SIG" | cut -c1-40)
[ -z "$SIG" ] && SIG="$SIG_DEFAULT"
# --- sig-derive-end ---

# The pool's config, from what is set in the app right now. Waits while there is
# no payout address, or one that cannot be paid: SV2 is off then.
use_settings() {
    SAID=""
    while :; do
        SETTINGS=$(saved_settings)
        PAYOUT=$(saved_address)
        if [ -z "$PAYOUT" ]; then
            if [ "$SAID" != "none" ]; then
                echo "[entrypoint] SV2 idle: waiting for payout address (dashboard toggle or PAYOUT_ADDRESS env)"
                SAID="none"
            fi
        # addr_to_script exits non-zero on a bad address. `if` is exempt from
        # errexit: surface the real reason, then wait for a corrected address
        # rather than thrashing.
        elif OUT=$(python3 /usr/local/bin/addr_to_script.py "$PAYOUT" 2>&1); then
            PAYOUT_SCRIPT="$OUT"
            if [ -n "$SAID" ]; then echo "[entrypoint] payout address received, starting SV2"; fi
            break
        elif [ "$SAID" != "$PAYOUT" ]; then
            echo "[entrypoint] ERROR: payout address '$PAYOUT' rejected: $OUT"
            echo "[entrypoint] SV2 idle - set a valid address on the dashboard's Stratum V2 card"
            SAID="$PAYOUT"
        fi
        sleep 5
    done
    echo "[entrypoint] payout script: raw($PAYOUT_SCRIPT)"

    SPM="6.0"
    if [ -f "$DATA/shares_per_minute" ]; then
        CAND=$(tr -cd '0-9.' < "$DATA/shares_per_minute")
        case "$CAND" in
            ''|*..*) : ;;
            *) SPM="$CAND" ;;
        esac
    fi
    echo "[entrypoint] shares_per_minute=$SPM"
    # Miner-rollable extranonce2 space, written by the dashboard's SV2 card.
    # Consumed by patches/0002 via SV2_EXTRANONCE2_BYTES. Clamp here too: the
    # patch also falls back to 16, but a silent fallback with no log is a bad
    # way to find out your setting was ignored. More than 24 don't fit: SV2
    # allows 32 for the whole extranonce, and 8 of them are the pool's own.
    XN=16
    if [ -f "$DATA/extranonce2_bytes" ]; then
        CAND=$(tr -cd '0-9' < "$DATA/extranonce2_bytes")
        if [ -n "$CAND" ] && [ "$CAND" -ge 4 ] 2>/dev/null && [ "$CAND" -le 32 ] 2>/dev/null; then
            XN="$CAND"
            if [ "$XN" -gt 24 ]; then
                echo "[entrypoint] extranonce2_bytes=$XN is more than the pool has room for; using 24"
                XN=24
            fi
        else
            echo "[entrypoint] WARNING: extranonce2_bytes='$CAND' out of range 4-32; using 16"
        fi
    fi
    export SV2_EXTRANONCE2_BYTES="$XN"
    echo "[entrypoint] extranonce2 bytes: $XN (client rollable search space)"

    echo "[entrypoint] coinbase tag: /$SIG//"
    sed -e "s|__AUTH_PUB__|$PUB|" \
        -e "s|__STATIC_KEY__|$STATIC_KEY|" \
        -e "s|__PAYOUT_SCRIPT__|$PAYOUT_SCRIPT|" \
        -e "s|__SHARES_PER_MINUTE__|$SPM|" \
        -e "s|__POOL_SIGNATURE__|$SIG|" \
        "$POOL_CFG_TEMPLATE" > "$POOL_CFG"
    printf '%s' "$SETTINGS" > "$RUNS_WITH"
}
use_settings

export SHIM_AUTH_PUB="$PUB" SHIM_STATIC_KEY="$STATIC_KEY"
export BRIDGE_ADDR="${BRIDGE_ADDR:-bridge:8443}"
echo "[entrypoint] starting Noise shim"
/usr/local/bin/noise-tp-shim &
sleep 2
# telemetry: dashboard tails this file from the shared volume
SV2_LOG="$DATA/pool_sv2.log"
touch "$SV2_LOG" && chmod 644 "$SV2_LOG"
touch "$DATA/sv2_blocks.jsonl" && chmod 666 "$DATA/sv2_blocks.jsonl"
# never-lose-a-block: the bridge (non-root uid 1000) persists candidate
# blocks here; the volume root is root-owned, so create it root-side.
mkdir -p "$DATA/pending_blocks" && chmod 777 "$DATA/pending_blocks"
( MIN=0
  while sleep 60; do
    MIN=$((MIN + 1))
    if [ "$MIN" -ge 1440 ]; then MIN=0; issue_certificate; fi
    SZ=$(stat -c%s "$SV2_LOG" 2>/dev/null || echo 0)
    if [ "$SZ" -gt 16777216 ]; then
        # truncate IN PLACE: cat > keeps the same inode, so tee's append
        # handle stays attached. mv would strand the writer on a deleted
        # inode and blind the dashboard (learned overnight, the hard way).
        tail -c 8388608 "$SV2_LOG" > "$SV2_LOG.tmp" \
            && cat "$SV2_LOG.tmp" > "$SV2_LOG" \
            && rm -f "$SV2_LOG.tmp"
        echo "[entrypoint] rotated pool_sv2.log in place"
    fi
  done ) &
# 1.5.57: what is saved in the app counts within seconds. pool_sv2 reads its
# config once, as it starts, so a new payout address counted only after the app
# had been restarted, and nothing said so: a block found in between would have
# paid the old one. Now pool_sv2 is stopped, and the loop below starts it again
# with what is set. An address that cannot be paid changes nothing: it goes on
# with the one it has. With none (SV2 switched off) it stays stopped.
( while sleep 5; do
    if [ -f "$POOL_PID" ] && changed; then
        NOW=$(saved_settings); sleep 1                       # not in the middle of saving them
        if [ "$NOW" = "$(saved_settings)" ] && [ -f "$POOL_PID" ]; then
            echo "[entrypoint] other settings were saved: pool_sv2 starts again with them"
            kill "$(cat "$POOL_PID")" 2>/dev/null || true
            rm -f "$POOL_PID"
        fi
    fi
  done ) &
# Keep pool_sv2 running. It stops itself when its link to the template
# provider breaks (the bridge restarted, or the node it talks to did); the shim
# then hands the next pool session a fresh bridge connection. Before, the
# container ended there: `| tee` masked the exit code, so restart: on-failure
# never fired and SV2 mining stayed down until the app was restarted.
while :; do
    [ -f "$STATIC_KEY" ] || issue_certificate
    if changed; then use_settings; fi
    # into the log too: each pool_sv2 counts its connections' downstream_ids
    # from 1, so the dashboard forgets the last one's miner IPs here (1.5.6)
    echo "[entrypoint] starting pool_sv2" | tee -a "$SV2_LOG"
    { sh -c 'echo $$ > "$1"; exec /usr/local/bin/pool_sv2 -c "$2"' sh "$POOL_PID" "$POOL_CFG" 2>&1 || true; } | tee -a "$SV2_LOG"
    rm -f "$POOL_PID"
    if changed; then
        echo "[entrypoint] pool_sv2 stopped; starting it again with what is set now" | tee -a "$SV2_LOG"
    else
        echo "[entrypoint] pool_sv2 stopped; starting it again in 5 s" | tee -a "$SV2_LOG"
        sleep 5
    fi
done
