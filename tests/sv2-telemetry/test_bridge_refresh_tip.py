#!/usr/bin/env python3
"""A template refresh that finds the tip already moved must announce it.

The bridge refreshes templates on a timer ("mempool-refresh") and learns of new
blocks from ZMQ/a poll ("new-block"). When a refresh's getblocktemplate already
sits on a new tip the watchers have not reported yet, it used to go out as a
plain NewTemplate(future=False): the pool hung it on its OLD prevhash, so miners
worked the old tip with the new tip's BIP34 height, and a solution came back
that the bridge rebuilt on the new tip -- an invalid block (the regtest e2e run
caught one as high-hash). Now such a refresh is sent like a new block: a future
NewTemplate, then SetNewPrevHash for the new tip, and the watchers are told so
they do not announce the same tip again.
Python 3 stdlib only.
"""
import asyncio, os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "sv2", "bridge"))
os.environ.setdefault("SV2_DATA", tempfile.mkdtemp(prefix="sv2-refresh-"))

import bchn_sv2_bridge as br  # noqa: E402

FAILURES = []
NEW_TEMPLATE, SET_NEW_PREV_HASH = 0x71, 0x72


def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f": {detail}"))
    if not cond:
        FAILURES.append(name)


class Node:
    def __init__(self):
        self.prev, self.height = "11" * 32, 101

    async def get_template(self):
        return {"version": 0x20000000, "previousblockhash": self.prev, "transactions": [],
                "coinbasevalue": 5000000000, "curtime": 1796760000, "bits": "207fffff",
                "height": self.height}

    async def best_hash(self):
        return self.prev


class Client:
    """Collects the frames the bridge writes to a pool connection."""
    def __init__(self):
        self.buf = b""

    def write(self, b):
        self.buf += b

    async def drain(self):
        pass

    def frames(self):
        out, b = [], self.buf
        while len(b) >= 6:
            n = b[3] | (b[4] << 8) | (b[5] << 16)
            out.append((b[2], b[6:6 + n]))
            b = b[6 + n:]
        self.buf = b""
        return out


async def main():
    node, pool = Node(), Client()
    b = br.Bridge(node, log=lambda m: None)
    b.clients.add(pool)

    await b.push_template("constraints")
    f = pool.frames()
    check("first template: a future NewTemplate, then SetNewPrevHash",
          [t for t, _ in f] == [NEW_TEMPLATE, SET_NEW_PREV_HASH] and f[0][1][8] == 1, f)

    await b.push_template("mempool-refresh")
    f = pool.frames()
    check("a refresh on the same tip: one NewTemplate(future=False), no SetNewPrevHash",
          [t for t, _ in f] == [NEW_TEMPLATE] and f[0][1][8] == 0, f)

    # a block arrives; the watchers have not seen it yet when the refresh runs
    node.prev, node.height = "ab" + "22" * 31, 102
    await b.push_template("mempool-refresh")
    f = pool.frames()
    check("a refresh that finds a new tip: a future NewTemplate, then SetNewPrevHash",
          [t for t, _ in f] == [NEW_TEMPLATE, SET_NEW_PREV_HASH] and f[0][1][8] == 1, f)
    prev_in_msg = f[1][1][8:40][::-1].hex() if len(f) == 2 else None
    check("the SetNewPrevHash carries the new tip", prev_in_msg == node.prev, prev_in_msg)
    check("the watchers are told, so they do not announce the same tip again", b.last_tip == node.prev,
          b.last_tip)
    tid = int.from_bytes(f[0][1][:8], "little")
    check("the new template is kept for the solution path, on the new tip",
          tid in b.templates and b.templates[tid][2]["previousblockhash"] == node.prev)

    await b.push_template("mempool-refresh")
    f = pool.frames()
    check("the next refresh on that tip is a plain one again",
          [t for t, _ in f] == [NEW_TEMPLATE] and f[0][1][8] == 0, f)


asyncio.run(main())
if FAILURES:
    print(f"\n{len(FAILURES)} failure(s)")
    sys.exit(1)
print("\nall bridge refresh/tip checks passed")
