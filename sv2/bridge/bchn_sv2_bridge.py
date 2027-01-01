#!/usr/bin/env python3
"""bchn_sv2_bridge.py — SV2 Template Provider bridge for Bitcoin Cash Node.
Stdlib only. Serves the SV2 template distribution protocol on TP_PORT to an
SRI-style pool role; talks GBT/submitblock to stock BCHN over JSON-RPC and
detects new blocks via best-hash polling (ZMQ hookup is a drop-in upgrade).

Usage on the box (env or args):
  BCHN_RPC_URL=http://sslabs-bitcoin-cash-node_bitcoind_1:8332 \
  BCHN_RPC_USER=bchn BCHN_RPC_PASS=... TP_PORT=8336 \
  python3 bchn_sv2_bridge.py

Design notes:
  - CTOR: full-template-push only. Every refresh is a complete NewTemplate.
  - Template cache keyed by template_id, retained by prevhash generation
    (current tip + one generation back), capped at MAX_TEMPLATES.
  - SubmitSolution: reconstruct via bch_tp_core, persist-to-disk FIRST, then
    submitblock with retry; local checks warn but never block submission,
    and unjudged blocks are resubmitted after restarts (never lose a block).
  - v1 scope: one downstream connection class, plaintext framing, no JD.
"""
import asyncio, base64, json, os, struct, time, urllib.error, urllib.request

import bch_tp_core as core
import sv2_framing as sv2

MAX_TEMPLATES = 64   # ~30 min of refreshes across two prevhash generations
REFRESH_SECS = 30
POLL_SECS = 2
POLL_SECS_ZMQ_OK = 15   # relaxed poll while ZMQ notifications are flowing

# --------------------------------------------- minimal ZMTP 3.x SUB client --
# Stdlib-only ZeroMQ subscriber: just enough to read bitcoind's PUB socket.
# Lesson from mkpool's zmq_client: notifications are edge-triggered in
# spirit -- drain every frame available, tolerate partial reads, and
# reconnect forever with backoff instead of going silent.
async def zmtp_sub_connect(host, port, topic: bytes):
    reader, writer = await asyncio.open_connection(host, port)
    greeting = (b"\xff" + b"\x00" * 8 + b"\x7f" + b"\x03\x01"
                + b"NULL" + b"\x00" * 16 + b"\x00" + b"\x00" * 31)
    writer.write(greeting); await writer.drain()
    peer = await reader.readexactly(64)
    if peer[:1] != b"\xff" or peer[10:11] != b"\x03":
        raise RuntimeError("peer is not ZMTP 3.x")

    # A ZMTP long frame declares its length as a U64 \u2014 up to 2^64. We only
    # subscribe to hashblock (32 bytes) on a trusted local BCHN, so anything
    # near that cap means the endpoint is not what we think it is.
    ZMTP_MAX_FRAME = 1 << 20

    async def read_frame():
        flags = (await reader.readexactly(1))[0]
        if flags & 0x02:
            ln = int.from_bytes(await reader.readexactly(8), "big")
        else:
            ln = (await reader.readexactly(1))[0]
        if ln > ZMTP_MAX_FRAME:
            raise ValueError("ZMTP frame length %d exceeds %d" % (ln, ZMTP_MAX_FRAME))
        return flags, await reader.readexactly(ln)

    def meta(k, v):
        return bytes([len(k)]) + k + len(v).to_bytes(4, "big") + v
    ready = b"\x05READY" + meta(b"Socket-Type", b"SUB")
    writer.write(bytes([0x04, len(ready)]) + ready); await writer.drain()
    while True:                                   # peer handshake
        flags, body = await read_frame()
        if flags & 0x04:
            if body[:6] == b"\x05READY": break
            if body[:6] == b"\x05ERROR": raise RuntimeError("ZMTP ERROR from peer")
        else:
            break                                 # tolerate eager peers
    writer.write(bytes([0x00, 1 + len(topic)]) + b"\x01" + topic)
    await writer.drain()
    return reader, writer, read_frame

def zmq_block_hash(raw: bytes) -> str:
    """The block hash in a ZMQ hashblock message, in RPC (display) order.

    bitcoind -- and BCHN after it -- publishes hashblock already reversed into
    display order, the order getbestblockhash returns. Through 1.5.9 the bridge
    reversed it once more, so the ZMQ tip never matched the poll's: every block
    looked like a second new tip to the poll and went to the pool twice (two
    SetNewPrevHash, the miners' work restarted twice). Gavin's log showed it as
    "new tip 89d9e0d5... (zmq)" then "new tip 0000000000000000... (poll)" for
    each block. A block hash in display order starts with zeros: take whichever
    way round does, so a publisher in internal order would read right too."""
    h = raw.hex()
    if not h.startswith("00000000"):
        r = raw[::-1].hex()
        if r.startswith("00000000"):
            return r
    return h


def target_le32_from_nbits(nbits: int) -> bytes:
    return core.target_from_nbits(nbits).to_bytes(32, "little")

# ------------------------------------------------------------ node sources --
class RealNode:
    """Stock BCHN over JSON-RPC. Poll-based tip detection (2s); swap in ZMQ
    on 28332 later without touching the rest.

    `fallback` is the old shared login, used only while the Bitcoin Cash Node
    app may still be on a release that knows nothing else (the next release
    drops it). A 401 moves to the next login and remembers it; the per-device
    login is retried every 10 minutes."""
    def __init__(self, url, user, password, fallback=None):
        self.url = url
        self.auths = [self._basic(user, password)]
        if fallback and all(fallback) and tuple(fallback) != (user, password):
            self.auths.append(self._basic(*fallback))
        self.cur, self.cur_at = 0, 0.0
    @property
    def auth(self):
        return self.auths[self.cur]
    @staticmethod
    def _basic(user, password):
        return base64.b64encode(f"{user}:{password}".encode()).decode()
    def _post(self, auth, method, params):
        req = urllib.request.Request(
            self.url,
            data=json.dumps({"id": 1, "method": method,
                             "params": params or []}).encode(),
            headers={"Authorization": "Basic " + auth,
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    def _rpc(self, method, params=None):
        if self.cur and time.time() - self.cur_at > 600:
            self.cur = 0
        n = len(self.auths)
        for k in range(n):
            i = (self.cur + k) % n
            try:
                out = self._post(self.auths[i], method, params)
            except urllib.error.HTTPError as e:
                if e.code == 401 and k < n - 1:
                    continue
                raise
            if i != self.cur:
                self.cur, self.cur_at = i, time.time()
                print("[bridge] node accepted " + ("its per-device login" if i == 0 else
                      "only the old shared login (update the Bitcoin Cash Node app)"), flush=True)
            if out.get("error"): raise RuntimeError(str(out["error"]))
            return out["result"]
    async def rpc(self, method, params=None):
        return await asyncio.get_event_loop().run_in_executor(
            None, self._rpc, method, params)
    async def get_template(self):
        return await self.rpc("getblocktemplate", [{}])
    async def best_hash(self):
        return await self.rpc("getbestblockhash")
    async def submit_block(self, hexblock):
        return await self.rpc("submitblock", [hexblock])

# ------------------------------------------------------------------ bridge --
class Bridge:
    def __init__(self, node, log=print):
        self.node = node
        self.log = log
        self.templates = {}          # template_id -> (created, mapped, gbt without its transactions)
        self._txs = {}               # the newest template's: txid -> (txid, hex)
        self.next_id = int(time.time())
        self.clients = set()
        self.last_prev = None
        self.prev_prev = None
        self.last_tip = None         # RPC-form hex; shared by poll + ZMQ watchers
        self.zmq_ok = False
        # 1.5.11: one push at a time. A mempool refresh whose getblocktemplate
        # read the node just before a block, and answered after that block's
        # push, used to go out second: as a "new tip" back to the block
        # before, the miners' work moved back onto it, until the tip poll
        # caught it up to 15 s later. In turn, each push's template is the
        # node's newest when it is sent.
        self._push_lock = None

    def map_template(self, gbt, future=False):
        # Salted with the template id: every template, refreshes on a quiet
        # mempool included, gets its own coinbase, so the pool never hands a
        # miner a job identical to the last one (duplicate shares, issue #1).
        tid = self.next_id; self.next_id += 1
        t = core.gbt_to_new_template(gbt, salt=tid)
        t["template_id"] = tid
        t["future_template"] = future
        return t

    def _share_transactions(self, t):
        """1.5.41: one copy of each transaction, however many templates it is
        in. It waits in the mempool for a while, so the up to MAX_TEMPLATES
        kept here have nearly all of them in common, and every
        getblocktemplate brought its text along anew: 150 MB after a few
        days. What a template says stays the same, byte for byte."""
        had, self._txs = self._txs, {}
        ids, txs = t["_txids_le"], t["_tx_hex"]
        for i, (txid, data) in enumerate(zip(ids, txs)):
            old = had.get(txid)
            if old is None or old[1] != data:
                old = (txid, data)
            self._txs[txid] = old
            ids[i], txs[i] = old

    async def push_template(self, reason):
        """SPEC FLOW: reasons 'constraints' and 'new-block' send
        NewTemplate(future=True) THEN SetNewPrevHash; 'mempool-refresh'
        sends NewTemplate(future=False) only (relates to last prevhash).

        1.5.57: after a SetNewPrevHash the same template follows at once as an
        ordinary one (future=False). An Antminer with TNA-OS gets the first
        job of a new block wrong: everything it found on the one that
        SetNewPrevHash starts was refused as difficulty-too-low, until the
        next refresh up to 30 s later. In the log of Gavin's S19 XP that was 8
        of 8 shares after three blocks, and 0 of 630 on ordinary jobs; the
        NerdQAxe++ beside it had none. On Bitcoin it does not show, where the
        difficulty (nbits) stays the same for two weeks: here it changes with
        every block. With an ordinary job right behind it, the wrong one lasts
        a moment, and a miner that had it right just gets its next job.

        RETENTION: templates are kept by PREVHASH GENERATION, not wall clock.
        Everything built on the current tip stays valid until the tip moves;
        the full previous generation is kept one block longer so a solution
        racing a new-block push (or competing at the same height) can still
        be reconstructed and submitted. The old 120s TTL could prune a
        template a slow miner was still working — a lost block."""
        if self._push_lock is None:
            self._push_lock = asyncio.Lock()
        async with self._push_lock:
            return await self._push_template(reason)

    async def _push_template(self, reason):
        gbt = await self.node.get_template()
        # A refresh can see the tip move before the ZMQ/poll watcher does. Sent
        # as a plain (future=False) template it would ride the pool's OLD
        # prevhash: jobs on the old tip carrying the new tip's BIP34 height,
        # and a solution this bridge rebuilds on the new tip -- an invalid
        # block. Treat it as the new block it is (future template, then
        # SetNewPrevHash) and tell the watchers, so they do not push it twice.
        tip_moved = (self.last_prev is not None
                     and gbt["previousblockhash"] != self.last_prev)
        # 1.5.11: a "new-block" push whose template is still on the tip the
        # pool already has (the node's getblocktemplate not caught up with
        # its own block notice) is only a refresh: a second SetNewPrevHash
        # for the same tip would just make the miners throw their work away.
        # A pool that has just connected ("constraints") always gets one.
        with_prevhash = (reason == "constraints" or tip_moved
                         or (reason == "new-block" and self.last_prev is None))
        if tip_moved and reason == "mempool-refresh":
            self.last_tip = gbt["previousblockhash"]
            reason = "mempool-refresh found a new tip"
        elif reason == "new-block" and not with_prevhash:
            reason = "new-block, but the node's template is still on the last tip"
        t = self.map_template(gbt, future=with_prevhash)
        tid = t["template_id"]
        # 1.5.57: the same work as an ordinary job, right behind the first one
        again = self.map_template(gbt) if with_prevhash else None
        made = [x for x in (t, again) if x]
        for x in made:
            self._share_transactions(x)
            # x has the transactions, all that a block needs of them
            self.templates[x["template_id"]] = (
                time.time(), x,
                {k: v for k, v in gbt.items() if k != "transactions"})
        ours = {x["template_id"] for x in made}
        new_prev = gbt["previousblockhash"]
        if new_prev != self.last_prev:
            self.prev_prev = self.last_prev
            self.last_prev = new_prev
        keep = {self.last_prev, self.prev_prev}
        for k in [k for k, v in self.templates.items()
                  if v[2]["previousblockhash"] not in keep]:
            del self.templates[k]
        # absolute memory cap: evict oldest first, but never the ones we just
        # created
        while len(self.templates) > MAX_TEMPLATES:
            oldest = min((k for k in self.templates if k not in ours),
                         key=lambda k: self.templates[k][0])
            del self.templates[oldest]
        nt = sv2.build_new_template(t)
        pv = sv2.build_set_new_prev_hash(
            tid, core.h2b_le(gbt["previousblockhash"]), gbt["curtime"],
            t["nbits"], target_le32_from_nbits(t["nbits"]))
        dead = []
        for wtr in self.clients:
            try:
                wtr.write(nt)
                if with_prevhash:
                    wtr.write(pv)
                    wtr.write(sv2.build_new_template(again))
                await wtr.drain()
            except Exception:
                dead.append(wtr)
        for d in dead: self.clients.discard(d)
        self.log(f"[bridge] template {tid} pushed ({reason}"
                 f"{', future+prevhash, then ' + str(again['template_id']) if again else ''}): "
                 f"h{gbt['height']} {len(gbt['transactions'])} txs "
                 f"-> {len(self.clients)} client(s)")
        return tid, nt, pv

    # ---- NEVER-LOSE-A-BLOCK submit path -----------------------------------
    # Contract: once a solution arrives, the candidate block hex is persisted
    # to disk BEFORE the first submit attempt; local reconstruction checks are
    # logged as warnings but never block submission; submitblock is retried
    # with backoff; anything the node never judged survives restarts and is
    # resubmitted until the node gives a definitive answer.
    def _pending_dir(self):
        d = os.path.join(os.environ.get("SV2_DATA", "/data"), "pending_blocks")
        try:
            os.makedirs(d, exist_ok=True)
            probe = os.path.join(d, ".w")
            with open(probe, "w") as f:
                f.write("1")
            os.unlink(probe)
            return d
        except OSError as e:
            # volume unwritable for our uid: degrade to a container-local dir
            # (survives restarts, NOT container recreation) and say so loudly
            # ONCE per boot rather than erroring every resubmitter pass.
            fb = "/tmp/pending_blocks"
            os.makedirs(fb, exist_ok=True)
            if not getattr(self, "_pending_warned", False):
                self._pending_warned = True
                self.log(f"[bridge] !!!! {d} not writable ({e}); pending "
                         f"blocks persisting to {fb} (container-local — "
                         f"update the sv2-pool image to fix permissions)")
            return fb

    def _persist_pending(self, height, bh, block_hex):
        p = os.path.join(self._pending_dir(), f"{height}_{bh}.hex")
        tmp = p + ".tmp"
        with open(tmp, "w") as f:
            f.write(block_hex)
            f.flush(); os.fsync(f.fileno())
        os.replace(tmp, p)
        return p

    async def _submit_with_retry(self, block_hex, bh, height):
        """Returns (judged, result). judged=True means the node saw the block
        and answered (incl. rejection strings) — resubmitting cannot help.
        judged=False means transport failure; the pending file stays."""
        delays = (0, 0.5, 1, 2, 4, 8, 15, 30)
        last = None
        for i, d in enumerate(delays):
            if d:
                await asyncio.sleep(d)
            try:
                res = await self.node.submit_block(block_hex)
                return True, res
            except Exception as e:
                last = e
                self.log(f"[bridge] !! submitblock attempt {i+1}/{len(delays)} "
                         f"failed for {bh} (h{height}): {e}")
        self.log(f"[bridge] !!!! ALL submit attempts failed for h{height} {bh}; "
                 f"block persisted for resubmission: {last}")
        return False, None

    def _record_block(self, height, bh, res):
        try:
            rec = {"height": height, "hash": bh,
                   "time": int(time.time()), "result": res or "accepted"}
            with open(os.path.join(os.environ.get("SV2_DATA", "/data"),
                                   "sv2_blocks.jsonl"), "a") as f:
                f.write(json.dumps(rec) + "\n")
        except Exception as e:
            self.log(f"[bridge] block record write failed (non-fatal): {e}")

    async def _judge_and_finish(self, block_hex, bh, height, pending_path):
        judged, res = await self._submit_with_retry(block_hex, bh, height)
        if not judged:
            return None                      # pending file remains on disk
        if res is None:
            self.log(f"[bridge] ***** BLOCK ACCEPTED at height {height} "
                     f"hash {bh} *****")
        elif res in ("duplicate", "inconclusive"):
            # a soft result can still become canonical; do not treat as loss.
            self.log(f"[bridge] ** submitblock soft result '{res}' at height "
                     f"{height} hash {bh}; block may still win")
        else:
            self.log(f"[bridge] !! submitblock returned: {res} "
                     f"(h{height} {bh})")
        if res is None or res in ("duplicate", "inconclusive"):
            # same-height race protection: force our own node onto our block.
            # Runs for soft results too; that is exactly the race case.
            try:
                await self.node.rpc("preciousblock", [bh])
                self.log(f"[bridge] preciousblock set on {bh}")
            except Exception as e:
                self.log(f"[bridge] preciousblock failed (non-fatal): {e}")
        self._record_block(height, bh, res)
        if pending_path:
            try:
                os.unlink(pending_path)
            except Exception:
                pass
        return res

    async def handle_submit_solution(self, sol):
        try:
            return await self._handle_submit_solution(sol)
        except Exception as e:
            # A submit-path bug must never take the pool connection down.
            self.log(f"[bridge] !!!! unexpected error in submit path "
                     f"(connection preserved): {type(e).__name__}: {e}")

    async def _handle_submit_solution(self, sol):
        tid = sol["template_id"]
        entry = self.templates.get(tid)
        if entry is None:
            self.log(f"[bridge] !!!! solution for unknown/expired template {tid} "
                     f"— cannot reconstruct. Raw solution logged for forensics: "
                     f"{json.dumps({k: (v.hex() if isinstance(v, (bytes, bytearray)) else v) for k, v in sol.items()})}")
            return
        _, t, gbt = entry
        cb = sol["coinbase_tx"]
        self.log(f"[bridge] SOLUTION for template {tid}: "
                 f"nonce={sol['header_nonce']} ts={sol['header_timestamp']} "
                 f"cb={len(cb)}B")
        try:
            block, warns = core.reconstruct_block_from_coinbase(
                t, cb, sol["version"],
                sol["header_timestamp"], sol["header_nonce"])
        except (ValueError, AssertionError) as e:
            self.log(f"[bridge] !!!! coinbase unparseable, no block can be "
                     f"built: {e}; raw cb={cb.hex()}")
            return
        for w in warns:
            self.log(f"[bridge] !! reconstruction warning (submitting anyway): {w}")
        mintime = gbt.get("mintime")
        ts = sol["header_timestamp"]
        if mintime and (ts < int(mintime) or ts > int(time.time()) + 7200):
            # warn but NEVER self-censor a candidate block; the node decides.
            self.log(f"[bridge] !! header_timestamp {ts} outside sane range "
                     f"(mintime={mintime}); submitting anyway")
        bh = core.dsha(block[:80])[::-1].hex()
        block_hex = block.hex()
        pending_path = None
        try:
            pending_path = self._persist_pending(gbt["height"], bh, block_hex)
        except Exception as e:
            self.log(f"[bridge] !! could not persist pending block "
                     f"(continuing to submit): {e}")
        return await self._judge_and_finish(block_hex, bh, gbt["height"],
                                            pending_path)

    def _pending_dirs_all(self):
        """Every location a block may have been persisted to, including the
        container-local fallback used while the volume was unwritable. Scanned
        on every pass so a stranded block heals itself once perms are fixed."""
        dirs = []
        for d in (os.path.join(os.environ.get("SV2_DATA", "/data"),
                               "pending_blocks"), "/tmp/pending_blocks"):
            if os.path.isdir(d) and d not in dirs:
                dirs.append(d)
        return dirs

    async def pending_resubmitter(self):
        """On startup and every 60s: resubmit any block the node never judged.
        submitblock of an already-known block returns 'duplicate' — harmless."""
        while True:
            try:
                self._pending_dir()          # heal/probe the primary location
                for d in self._pending_dirs_all():
                    for fn in sorted(os.listdir(d)):
                        if not fn.endswith(".hex"):
                            continue
                        p = os.path.join(d, fn)
                        stem = fn[:-4]
                        height, _, bh = stem.partition("_")
                        try:
                            with open(p) as f:
                                block_hex = f.read().strip()
                        except Exception:
                            continue
                        if not block_hex:
                            os.unlink(p)
                            continue
                        self.log(f"[bridge] resubmitting persisted block "
                                 f"h{height} {bh} (from {d})")
                        await self._judge_and_finish(block_hex, bh,
                                                     int(height or 0), p)
            except Exception as e:
                self.log(f"[bridge] pending resubmitter error: {e}")
            await asyncio.sleep(60)

    MAX_CLIENTS = 8    # this TP serves our own SV2 pool, not the public

    async def handle_client(self, reader, writer):
        peer = writer.get_extra_info("peername")
        if len(self.clients) >= self.MAX_CLIENTS:
            self.log(f"[bridge] refusing {peer}: {self.MAX_CLIENTS} clients already connected")
            try: writer.close()
            except Exception: pass
            return
        self.log(f"[bridge] pool connected from {peer}")
        async def rd(n):
            d = await reader.readexactly(n)
            return d
        try:
            ext, mtype, payload = await self._read_frame(reader)
            if mtype != sv2.MSG_SETUP_CONNECTION:
                writer.close(); return
            sc = sv2.parse_setup_connection(payload)
            if sc["protocol"] != sv2.PROTOCOL_TEMPLATE_DISTRIBUTION:
                writer.write(sv2.frame(sv2.MSG_SETUP_CONNECTION_ERROR,
                    bytes(sv2.Writer().u32(0).str0_255("unsupported-protocol").b)))
                await writer.drain(); writer.close(); return
            writer.write(sv2.build_setup_success()); await writer.drain()
            self.clients.add(writer)
            # SPEC: template is sent in reply to CoinbaseOutputConstraints
            while True:
                ext, mtype, payload = await self._read_frame(reader)
                if mtype == sv2.MSG_COINBASE_OUTPUT_CONSTRAINTS:
                    c = sv2.parse_coinbase_output_constraints(payload)
                    self.log(f"[bridge] pool constraints: {c}")
                    await self.push_template("constraints")
                elif mtype == sv2.MSG_REQUEST_TX_DATA:
                    tid = sv2.parse_request_tx_data(payload)["template_id"]
                    entry = self.templates.get(tid)
                    if entry is None:
                        writer.write(sv2.frame(sv2.MSG_REQUEST_TX_DATA_ERROR,
                            bytes(sv2.Writer().u64(tid)
                                  .str0_255("template-id-not-found").b)))
                    else:
                        _, t, _g = entry
                        txs = [bytes.fromhex(h) for h in t["_tx_hex"]]
                        writer.write(sv2.build_request_tx_data_success(
                            tid, b"", txs))
                    await writer.drain()
                elif mtype == sv2.MSG_SUBMIT_SOLUTION:
                    await self.handle_submit_solution(
                        sv2.parse_submit_solution(payload))
                else:
                    self.log(f"[bridge] ignoring msg_type 0x{mtype:02x}")
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        except (ValueError, AssertionError, struct.error) as e:
            self.log(f"[bridge] !! malformed frame from {peer}; dropping connection: {e}")
        finally:
            self.clients.discard(writer)
            self.log(f"[bridge] pool disconnected {peer}")
            try: writer.close()
            except Exception: pass

    async def _read_frame(self, reader):
        hdr = await reader.readexactly(6)
        ext = struct.unpack("<H", hdr[0:2])[0]
        mtype = hdr[2]
        length = struct.unpack("<I", hdr[3:6] + b"\x00")[0]
        # Declared length is attacker input. Bound it BEFORE readexactly, or one
        # peer makes us buffer megabytes off six bytes of header. ValueError is
        # already caught by handle_client, which drops the connection.
        sv2.check_frame_len(mtype, length)
        payload = await reader.readexactly(length) if length else b""
        return ext, mtype, payload

    async def tip_watcher(self):
        while True:
            try:
                cur = await self.node.best_hash()
                if self.last_tip is not None and cur != self.last_tip:
                    self.last_tip = cur
                    self.log(f"[bridge] new tip {cur[:16]}… (poll)")
                    await self.push_template("new-block")
                else:
                    self.last_tip = cur
            except Exception as e:
                # Log the first failure, then every 60th. A persistent failure
                # (e.g. the BCHN hostname not resolving) used to log ~11x/min,
                # which rotated the entrypoint banner out of the pool log --
                # the noise erased the evidence needed to debug a different
                # problem. Mining does not depend on this poll (ZMQ + the TP
                # socket carry templates); it is a belt-and-braces tip check.
                self._tip_errs = getattr(self, "_tip_errs", 0) + 1
                if self._tip_errs == 1 or self._tip_errs % 60 == 0:
                    self.log(f"[bridge] tip poll error (x{self._tip_errs}): {e}")
            else:
                if getattr(self, "_tip_errs", 0):
                    self.log(f"[bridge] tip poll recovered after {self._tip_errs} failures")
                self._tip_errs = 0
            await asyncio.sleep(POLL_SECS_ZMQ_OK if self.zmq_ok else POLL_SECS)

    async def on_hashblock(self, raw):
        """A ZMQ hashblock message: push the new tip, unless it is the one we have.

        1.5.11: if the template the node gives back is still on the block
        before (its getblocktemplate not caught up with the notice yet), ask
        again shortly. Through 1.5.9 the poll's second push of every block
        covered that by accident; after 1.5.10's fix nothing did."""
        h = zmq_block_hash(raw)
        if h != self.last_tip:
            self.last_tip = h
            self.log(f"[bridge] new tip {h[:16]}… (zmq)")
            for attempt in range(4):
                try:
                    await self.push_template("new-block")
                except Exception as e:
                    self.log(f"[bridge] zmq-triggered push error: {e}")
                if self.last_prev == h or self.last_tip != h:
                    break                       # on it -- or a newer tip took over
                await asyncio.sleep(0.5)
            else:
                self.log(f"[bridge] the node's template is not on {h[:16]}… yet; the tip poll takes it from here")
                self.last_tip = self.last_prev    # so the poll sees the tip move and pushes it

    async def zmq_watcher(self):
        addr = os.environ.get("ZMQ_ADDR", "")
        if not addr:
            self.log("[bridge] ZMQ_ADDR unset; poll-only tip detection")
            return
        hp = addr.replace("tcp://", "").rsplit(":", 1)
        host, port = hp[0], int(hp[1])
        backoff = 1
        while True:
            writer = None
            try:
                reader, writer, read_frame = await zmtp_sub_connect(host, port, b"hashblock")
                self.zmq_ok = True
                backoff = 1
                self.log(f"[bridge] ZMQ hashblock subscribed at {host}:{port}")
                parts = []
                while True:
                    flags, body = await read_frame()
                    if flags & 0x04:
                        continue                       # command frames: ignore
                    parts.append(body)
                    if flags & 0x01:
                        continue                       # MORE parts coming
                    if parts and parts[0] == b"hashblock" and len(parts) >= 2:
                        await self.on_hashblock(parts[1])
                    parts = []
            except Exception as e:
                if self.zmq_ok:
                    self.log(f"[bridge] ZMQ lost ({e}); falling back to 2s poll, reconnecting")
                self.zmq_ok = False
                try:
                    if writer: writer.close()
                except Exception:
                    pass
                await asyncio.sleep(min(backoff, 30))
                backoff = min(backoff * 2, 30)

    async def refresher(self):
        while True:
            await asyncio.sleep(REFRESH_SECS)
            if self.clients:
                try: await self.push_template("mempool-refresh")
                except Exception as e: self.log(f"[bridge] refresh error: {e}")

    async def run(self, host, port):
        server = await asyncio.start_server(self.handle_client, host, port)
        self.log(f"[bridge] TP listening on {host}:{port}")
        async with server:
            await asyncio.gather(server.serve_forever(),
                                 self.tip_watcher(), self.refresher(),
                                 self.zmq_watcher(),
                                 self.pending_resubmitter())

if __name__ == "__main__":
    node = RealNode(os.environ.get("BCHN_RPC_URL", "http://127.0.0.1:8332"),
                    os.environ.get("BCHN_RPC_USER", "bchn"),
                    os.environ.get("BCHN_RPC_PASS", ""),
                    fallback=(os.environ.get("BCHN_RPC_LEGACY_USER", ""),
                              os.environ.get("BCHN_RPC_LEGACY_PASS", "")))
    b = Bridge(node)   # payout lives in the SRI pool config, per spec
    asyncio.run(b.run(os.environ.get("TP_HOST", "0.0.0.0"),
                      int(os.environ.get("TP_PORT", "8336"))))
