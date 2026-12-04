#!/usr/bin/env python3
"""Run inside a python:3.12-slim container with this repo's sv2/bridge at /app
and a regtest node at $URL. Uses the bridge's own classes, unchanged:

  1. two templates in a row (new block, then a refresh) on an unchanged
     mempool must have different coinbase prefixes -- otherwise the pool sends
     a job identical to the last one and miners re-find the same shares
     (issue #1, duplicate shares on SV2);
  2. a block built the way the SRI pool builds it (template prefix, pool tag,
     extranonce, payout outputs) and solved on regtest is accepted through the
     bridge's own submit path.

Prints KEY value lines for test_bchn_image.py to read.
"""
import asyncio, os, struct, sys

sys.path.insert(0, '/app')
os.environ['SV2_DATA'] = '/tmp/sv2'
os.makedirs('/tmp/sv2', exist_ok=True)
import bch_tp_core as core            # noqa: E402
import bchn_sv2_bridge as br          # noqa: E402


async def main():
    node = br.RealNode(os.environ['URL'], os.environ['U'], os.environ['P'])
    b = br.Bridge(node, log=lambda m: print(m, flush=True))
    h0 = await node.rpc('getblockcount')

    tid1, _, _ = await b.push_template('new-block')
    tid2, _, _ = await b.push_template('mempool-refresh')
    _, t1, g1 = b.templates[tid1]
    _, t2, g2 = b.templates[tid2]
    same = ([x['txid'] for x in g1['transactions']] == [x['txid'] for x in g2['transactions']]
            and g1['coinbasevalue'] == g2['coinbasevalue'] and g1['previousblockhash'] == g2['previousblockhash'])
    print('SAME_MEMPOOL', same, flush=True)
    print('PREFIX_DIFFERS', t1['coinbase_prefix'] != t2['coinbase_prefix'], flush=True)

    # the coinbase as SRI's job factory builds it
    t, gbt = t2, g2
    en = os.urandom(8)
    ssig = t['coinbase_prefix'] + core.push_data(b'/LoneStrike Cash//') + bytes([len(en)]) + en
    spk = bytes.fromhex(os.environ['SPK'])
    outs = core.varint(1) + struct.pack('<q', t['coinbase_tx_value_remaining']) + core.varint(len(spk)) + spk
    cb = (struct.pack('<i', t['coinbase_tx_version']) + core.varint(1) + b'\x00' * 32 + b'\xff' * 4
          + core.varint(len(ssig)) + ssig + struct.pack('<I', t['coinbase_tx_input_sequence'])
          + outs + struct.pack('<I', t['coinbase_tx_locktime']))
    root = core.fold_coinbase_with_path(core.dsha(cb), t['merkle_path'])
    ts = max(int(gbt['curtime']), int(gbt.get('mintime', 0)))
    hdr = None
    for nonce in range(1 << 22):
        hdr = core.serialize_header(gbt['version'], t['prev_hash'], root, ts, t['nbits'], nonce)
        if core.pow_ok(hdr, t['nbits']):
            break
    res = await b.handle_submit_solution({'template_id': tid2, 'coinbase_tx': cb, 'version': gbt['version'],
                                          'header_timestamp': ts, 'header_nonce': nonce})
    h1 = await node.rpc('getblockcount')
    best = await node.rpc('getbestblockhash')
    mine = core.dsha(hdr)[::-1].hex() == best
    print('HEIGHTS', h0, h1, flush=True)
    print('ACCEPTED', res is None and h1 == h0 + 1 and mine, flush=True)


asyncio.run(main())
