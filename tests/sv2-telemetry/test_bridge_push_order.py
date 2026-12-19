#!/usr/bin/env python3
"""1.5.11: the pool's miners are never moved back onto the block before.

  - A mempool refresh whose getblocktemplate read the node just before a new
    block, and answered after that block's push, went out second: as a "new
    tip" back to the block before. The miners worked on it until the tip poll
    caught it up, up to 15 s later. Pushes now go one at a time.
  - If the node's template is not on the block its ZMQ notice named yet, the
    bridge asks again shortly (through 1.5.9 the poll's second push of every
    block covered that by accident; 1.5.10 removed the double push).
  - Such a not-yet template goes out as a plain refresh: a second
    SetNewPrevHash for the tip the pool already has would only make the miners
    throw their work away. A pool that has just connected always gets one.

Python 3 stdlib only.
"""
import asyncio, os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "sv2", "bridge"))
os.environ.setdefault("SV2_DATA", tempfile.mkdtemp(prefix="sv2-order-"))

import bchn_sv2_bridge as br  # noqa: E402

FAILURES = []
SET_NEW_PREV_HASH = 0x72
OLD = "0000000000000000" + "11" * 24
NEW = "0000000000000000" + "22" * 24


def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f": {detail}"))
    if not cond:
        FAILURES.append(name)


class Node:
    """A node whose getblocktemplate can answer late, or lag its own tip."""
    def __init__(self):
        self.tip = OLD
        self.gbt_tip = None          # None: getblocktemplate follows the tip
        self.slow_next = 0

    async def get_template(self):
        prev = self.gbt_tip or self.tip        # what the node's template is on as the call starts
        slow, self.slow_next = self.slow_next, 0
        if slow:
            await asyncio.sleep(slow)
        return {"version": 0x20000000, "previousblockhash": prev, "transactions": [],
                "coinbasevalue": 312500000, "curtime": 1797694000, "bits": "1803a5f0",
                "height": 942100 if prev == OLD else 942101}

    async def best_hash(self):
        return self.tip


class Pool:
    def __init__(self):
        self.prevs = []
    def write(self, b):
        while len(b) >= 6:
            ln = b[3] | (b[4] << 8) | (b[5] << 16)
            if b[2] == SET_NEW_PREV_HASH:      # template_id u64, then prev_hash (32 bytes, internal order)
                self.prevs.append("new" if b[14:46][::-1].hex() == NEW else "old")
            b = b[6 + ln:]
    async def drain(self):
        pass


def bridge():
    n = Node()
    b = br.Bridge(n, log=lambda *a: None)
    p = Pool()
    b.clients.add(p)
    return n, b, p


async def refresh_races_a_block():
    n, b, p = bridge()
    await b.push_template("constraints")
    n.slow_next = 0.3
    refresh = asyncio.ensure_future(b.push_template("mempool-refresh"))   # reads the node before the block
    await asyncio.sleep(0.05)
    n.tip = NEW
    await b.on_hashblock(bytes.fromhex(NEW))
    await refresh
    return p.prevs, b.last_prev


async def template_lags_the_notice(lag_calls):
    n, b, p = bridge()
    await b.push_template("constraints")
    n.tip, n.gbt_tip = NEW, OLD
    calls = {"n": 0}
    orig = n.get_template

    async def lagging():
        calls["n"] += 1
        if calls["n"] > lag_calls:
            n.gbt_tip = None
        return await orig()
    n.get_template = lagging
    saved = br.asyncio.sleep
    br.asyncio.sleep = lambda s: saved(min(s, 0.01))     # the bridge's retry waits, made short
    try:
        await b.on_hashblock(bytes.fromhex(NEW))
    finally:
        br.asyncio.sleep = saved
    return p.prevs, b.last_prev, b.last_tip, calls["n"]


async def main():
    prevs, last = await refresh_races_a_block()
    check("a refresh racing a new block: the miners end on the new block", prevs[-1:] == ["new"] and last == NEW,
          prevs)
    check("  ...and are never sent back to the block before", prevs == ["old", "new"], prevs)

    prevs, last, tip, calls = await template_lags_the_notice(2)
    check("the node's template lagging its block notice: asked again until it is on the new block",
          last == NEW and prevs == ["old", "new"] and calls == 3, (prevs, calls))
    check("  ...the not-yet templates went out as plain refreshes (no second SetNewPrevHash for the old tip)",
          prevs.count("old") == 1, prevs)

    prevs, last, tip, calls = await template_lags_the_notice(99)
    check("still not on it after 4 tries: left to the tip poll (it will see the tip move)",
          calls == 4 and tip == OLD and last == OLD and prevs == ["old"], (prevs, tip == OLD, calls))

    n, b, p = bridge()
    await b.push_template("constraints")
    await b.push_template("constraints")       # the pool reconnects on the same tip
    check("a pool that (re)connects always gets SetNewPrevHash", p.prevs == ["old", "old"], p.prevs)
    await b.push_template("new-block")
    check("a new-block push still on the tip the pool has: a plain refresh", p.prevs == ["old", "old"], p.prevs)

    print(f"\n{'all bridge push-order checks passed' if not FAILURES else str(len(FAILURES)) + ' FAILED'}")
    sys.exit(1 if FAILURES else 0)


asyncio.run(main())
