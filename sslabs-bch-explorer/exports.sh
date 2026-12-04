# The Bitcoin Cash Node app's JSON-RPC login, derived from this Umbrel's seed
# exactly as that app's own exports.sh does, so this works whichever of the two
# apps updates first. Unique to each device; never in this repo.
export APP_SSLABS_BITCOIN_CASH_NODE_RPC_USER="lonestrike"
export APP_SSLABS_BITCOIN_CASH_NODE_RPC_PASS="$(derive_entropy "sslabs-bitcoin-cash-node-rpc-pass")"

# The Explorer's own MariaDB logins. Until 3.11.28 they were written in this
# repo, on a database every app on umbrel_main_network can reach. Derived from
# the Umbrel seed now; the db-login service moves existing installs over.
export APP_SSLABS_BCH_EXPLORER_DB_PASS="$(derive_entropy "sslabs-bch-explorer-db-pass")"
export APP_SSLABS_BCH_EXPLORER_DB_ROOT_PASS="$(derive_entropy "sslabs-bch-explorer-db-root-pass")"
