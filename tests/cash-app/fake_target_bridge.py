#!/usr/bin/env python3
"""TEST ONLY (tests/cash-app/test_cash_lifecycle.py): the app's own SV2 bridge,
from its image, telling the pool a network target as hard as mainnet's.

On regtest the network target is the easiest there is, so every share a miner
finds is also a block: the pool writes "Block Found" where a mainnet share
writes its "valid share" line, and counts blocks where mainnet counts shares.
Nothing a real miner's dashboard rows rest on could be tested there. Told a
mainnet-hard target, the pool logs and counts shares exactly as it does on
mainnet; the miners never find a "block" at that difficulty (and would one,
the node would judge it). Templates, blocks and everything else are the
image's bridge, untouched.

Nothing here is in any image the app runs: the test mounts this file into the
bridge's container and runs it in place of the bridge's own entrypoint.
"""
import asyncio
import os
import sys

sys.path.insert(0, "/app")            # the bridge, as its image installs it
import bchn_sv2_bridge as br          # noqa: E402

HARD = int(os.environ.get("E2E_POOL_NBITS", "1803a5f0"), 16)
_set_new_prev_hash = br.sv2.build_set_new_prev_hash


def _hard(template_id, prev_hash, header_timestamp, nbits, target):
    return _set_new_prev_hash(template_id, prev_hash, header_timestamp, HARD, br.target_le32_from_nbits(HARD))


br.sv2.build_set_new_prev_hash = _hard
print(f"[e2e] the pool is told nbits {HARD:08x}: its shares are shares, as on mainnet", flush=True)

node = br.RealNode(os.environ.get("BCHN_RPC_URL", "http://127.0.0.1:8332"),
                   os.environ.get("BCHN_RPC_USER", "bchn"),
                   os.environ.get("BCHN_RPC_PASS", ""))
asyncio.run(br.Bridge(node).run(os.environ.get("TP_HOST", "0.0.0.0"), int(os.environ.get("TP_PORT", "8443"))))
