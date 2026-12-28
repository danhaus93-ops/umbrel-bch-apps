#!/usr/bin/env python3
"""1.5.41: the bridge keeps each transaction once, however many templates it is in.

It keeps up to MAX_TEMPLATES templates, so that a block found on an older job
can still be put together. Until 1.5.40 each came with the node's whole answer,
and with its own copy of transactions that nearly all of them have in common.

  - the kept templates share those copies, and take a fraction of the memory
  - every one of them still says exactly what the node said: the block built from
    the oldest has the right transactions, in the right order
  - the same txid with other data (which cannot be on BCH) is not mixed up

Python 3 stdlib only.
"""
import asyncio, hashlib, os, random, sys, tempfile, tracemalloc

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "sv2", "bridge"))
os.environ.setdefault("SV2_DATA", tempfile.mkdtemp(prefix="sv2-memory-"))

import bch_tp_core as core  # noqa: E402
import bchn_sv2_bridge as br  # noqa: E402

FAILURES = []
R = random.Random(41)
PREV = "0000000000000000" + "11" * 24


def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f": {detail}"))
    if not cond:
        FAILURES.append(name)


def tx():
    d = R.randbytes(R.randint(190, 700))
    return {"data": d.hex(), "txid": core.dsha(d)[::-1].hex(), "hash": core.dsha(d)[::-1].hex(), "depends": [], "fee": 400, "sigops": 2}


class Node:
    """A mempool of 800 transactions of which a few change between templates; every answer is new objects, as from json."""
    def __init__(self):
        self.pool = [tx() for _ in range(800)]
        self.said = []

    async def get_template(self):
        del self.pool[:5]
        self.pool += [tx() for _ in range(5)]
        txs = [{k: (v[:1] + v[1:] if isinstance(v, str) else v) for k, v in x.items()} for x in sorted(self.pool, key=lambda x: x["txid"])]
        self.said.append(hashlib.sha256("".join(x["data"] for x in txs).encode()).hexdigest())
        return {"version": 0x20000000, "previousblockhash": PREV, "transactions": txs, "coinbasevalue": 312900000,
                "curtime": 1797694000, "mintime": 1797690000, "bits": "1803a5f0", "height": 942100}


async def main():
    n = Node()
    b = br.Bridge(n, log=lambda *a: None)
    tracemalloc.start()
    await b.push_template("constraints")
    one = tracemalloc.get_traced_memory()[0]
    for _ in range(br.MAX_TEMPLATES - 1):
        await b.push_template("mempool-refresh")
    said, n.said = n.said, []
    all_of_them = tracemalloc.get_traced_memory()[0]
    kept = [b.templates[k] for k in sorted(b.templates)]
    check(f"keeps {br.MAX_TEMPLATES} templates", len(kept) == br.MAX_TEMPLATES, len(kept))
    texts = {id(h) for _, t, _g in kept for h in t["_tx_hex"]}
    check("and each transaction in them once", len(texts) == 800 + 5 * (br.MAX_TEMPLATES - 1), len(texts))
    per = (all_of_them - one) / (br.MAX_TEMPLATES - 1)
    check("another template takes a fraction of the first", per < one / 20, (one, per))
    check("the node's answer is kept without its transactions", all("transactions" not in g and g["height"] == 942100 for _, _t, g in kept))
    check("every template still says what the node said",
          [hashlib.sha256("".join(t["_tx_hex"]).encode()).hexdigest() for _, t, _g in kept] == said)
    check("with the right txid for each", all(core.dsha(bytes.fromhex(h)) == i for h, i in zip(kept[0][1]["_tx_hex"], kept[0][1]["_txids_le"])))

    # a block from the oldest of them
    _, t, g = kept[0]
    ssig = t["coinbase_prefix"] + b"\x04test"
    cb = (b"\x02\x00\x00\x00\x01" + b"\x00" * 32 + b"\xff" * 4 + bytes([len(ssig)]) + ssig + b"\xff" * 4 + b"\x01"
          + (312900000).to_bytes(8, "little") + b"\x01\x51" + b"\x00" * 4)
    block, _w = core.reconstruct_block_from_coinbase(t, cb, g["version"], g["curtime"], 7)
    body = b"".join(bytes.fromhex(h) for h in t["_tx_hex"])
    check("a block built from the oldest has all its transactions, in order",
          block[80:] == core.varint(801) + cb + body and hashlib.sha256(body.hex().encode()).hexdigest() == said[0])
    check("and commits to them", block[36:68] == core.fold_coinbase_with_path(core.dsha(cb), t["merkle_path"]))

    # not possible on BCH, where the txid is the hash of all of it: but if it were, nothing gets mixed up
    b._txs[b"\x07" * 32] = (b"\x07" * 32, "aa")
    odd = {"_txids_le": [b"\x07" * 32], "_tx_hex": ["bb"]}
    b._share_transactions(odd)
    check("the same txid with other data stays as the node said it", odd["_tx_hex"] == ["bb"], odd["_tx_hex"])


asyncio.run(main())
print("FAILED: " + ", ".join(FAILURES) if FAILURES else "all good")
sys.exit(1 if FAILURES else 0)
