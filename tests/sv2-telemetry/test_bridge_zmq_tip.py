#!/usr/bin/env python3
"""1.5.10: each new block reaches the pool once.

BCHN (like bitcoind) publishes ZMQ hashblock in display order, the order RPC
returns. The bridge reversed it again, so the tip it remembered from ZMQ never
matched the one its poll read: every block was pushed twice, as Gavin's bridge
log showed on 2026-12-19 for every block,

    [bridge] new tip 89d9e0d5a15a8245... (zmq)
    [bridge] new tip 0000000000000000... (poll)

each push a NewTemplate(future) and a SetNewPrevHash, so the miners threw their
work away twice a block. Python 3 stdlib only.
"""
import asyncio, os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "sv2", "bridge"))
os.environ.setdefault("SV2_DATA", tempfile.mkdtemp(prefix="sv2-zmq-"))

import bchn_sv2_bridge as br  # noqa: E402

FAILURES = []
SET_NEW_PREV_HASH = 0x72
TIP = "0000000000000000" + "02ab4f9e5c" + "77" * 19      # a mainnet-looking block hash (display order)


def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f": {detail}"))
    if not cond:
        FAILURES.append(name)


class Node:
    def __init__(self, tip):
        self.prev, self.height = tip, 942100

    async def get_template(self):
        return {"version": 0x20000000, "previousblockhash": self.prev, "transactions": [],
                "coinbasevalue": 312500000, "curtime": 1797694000, "bits": "1803a5f0",
                "height": self.height}

    async def best_hash(self):
        return self.prev


class Client:
    def __init__(self):
        self.buf = b""

    def write(self, b):
        self.buf += b

    async def drain(self):
        pass

    def count(self, mtype):
        n, b = 0, self.buf
        while len(b) >= 6:
            ln = b[3] | (b[4] << 8) | (b[5] << 16)
            n += b[2] == mtype
            b = b[6 + ln:]
        return n


# ---- the hash itself -------------------------------------------------------------
display = bytes.fromhex(TIP)
check("display order (as BCHN publishes it) reads as RPC does", br.zmq_block_hash(display) == TIP,
      br.zmq_block_hash(display))
check("internal order would read right too", br.zmq_block_hash(display[::-1]) == TIP,
      br.zmq_block_hash(display[::-1]))
regtest = bytes.fromhex("5c" + "13" * 31)          # no leading zeros either way round
check("a hash without leading zeros is taken as sent", br.zmq_block_hash(regtest) == regtest.hex())


# ---- a block through the bridge: ZMQ first, then the poll -------------------------
async def one_block():
    node = Node(TIP)
    b = br.Bridge(node, log=lambda *a: None)
    b.last_prev = "0000000000000000" + "11" * 24     # the tip before this block
    b.last_tip = b.last_prev
    cl = Client()
    b.clients.add(cl)
    b.zmq_ok = True
    saved = br.POLL_SECS_ZMQ_OK
    br.POLL_SECS_ZMQ_OK = 0.01
    try:
        await b.on_hashblock(display)                    # ZMQ: the new block
        after_zmq = cl.count(SET_NEW_PREV_HASH)
        poll = asyncio.ensure_future(b.tip_watcher())    # the poll runs a few times
        await asyncio.sleep(0.1)
        poll.cancel()
        try:
            await poll
        except asyncio.CancelledError:
            pass
        await b.on_hashblock(display)                    # ZMQ repeats itself: nothing
        return after_zmq, cl.count(SET_NEW_PREV_HASH), b.last_tip
    finally:
        br.POLL_SECS_ZMQ_OK = saved

after_zmq, total, last_tip = asyncio.run(one_block())
check("the ZMQ notice pushes the block", after_zmq == 1, after_zmq)
check("the poll then finds the same tip and pushes nothing more", total == 1, f"{total} SetNewPrevHash")
check("the tip is remembered in RPC order", last_tip == TIP, last_tip)

print(f"\n{'all bridge zmq tip checks passed' if not FAILURES else str(len(FAILURES)) + ' FAILED'}")
sys.exit(1 if FAILURES else 0)
