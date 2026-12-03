# The Bitcoin Cash Node app's JSON-RPC login, derived from this Umbrel's seed
# exactly as that app's own exports.sh does, so this works whichever of the two
# apps updates first. Unique to each device; never in this repo.
export APP_SSLABS_BITCOIN_CASH_NODE_RPC_USER="lonestrike"
export APP_SSLABS_BITCOIN_CASH_NODE_RPC_PASS="$(derive_entropy "sslabs-bitcoin-cash-node-rpc-pass")"
