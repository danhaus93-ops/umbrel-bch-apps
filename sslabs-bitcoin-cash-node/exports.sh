export APP_SSLABS_BITCOIN_CASH_NODE_TOR_IP="10.21.22.50"

# JSON-RPC login for this node and the apps that use it (LoneStrike Cash,
# Fulcrum, Explorer). Derived from this Umbrel's seed, so it is unique to each
# device and never in this repo. Those apps derive the same value in their own
# exports.sh, so it does not matter which app updates first.
export APP_SSLABS_BITCOIN_CASH_NODE_RPC_USER="lonestrike"
export APP_SSLABS_BITCOIN_CASH_NODE_RPC_PASS="$(derive_entropy "sslabs-bitcoin-cash-node-rpc-pass")"

# Password for the Tor sidecar's control port. Up to 29.1.38 its hash in torrc
# was for a password published in this repo, and every app on
# umbrel_main_network can reach the port. Derived per device now: the tor
# service hashes it at start and bitcoind gets it on its command line.
export APP_SSLABS_BITCOIN_CASH_NODE_TOR_CONTROL_PASS="$(derive_entropy "sslabs-bitcoin-cash-node-tor-control-pass")"

# 29.1.49: this node stands in for the App Store's Bitcoin Cash Node
# (implements: bitcoin-cash-node in umbrel-app.yml), so an app that depends on
# that one, like LoneStrike Cash Dev, can be set to run on this one instead.
# Such an app reads the App Store node's names for these settings, so they are
# exported under those names too, the way Bitcoin Knots stands in for Bitcoin
# Core. The node itself is reached by its container name. ":=" keeps a value
# that an app sourced before this one already set.
export APP_SSLABS_BITCOIN_CASH_NODE_NODE_IP="sslabs-bitcoin-cash-node_bitcoind_1"
export APP_SSLABS_BITCOIN_CASH_NODE_RPC_PORT="8332"
export APP_SSLABS_BITCOIN_CASH_NODE_P2P_PORT="8335"
export APP_SSLABS_BITCOIN_CASH_NODE_ZMQ_HASHBLOCK_PORT="28332"

export APP_BITCOIN_CASH_NODE_NODE_IP="${APP_BITCOIN_CASH_NODE_NODE_IP:=${APP_SSLABS_BITCOIN_CASH_NODE_NODE_IP}}"
export APP_BITCOIN_CASH_NODE_TOR_IP="${APP_BITCOIN_CASH_NODE_TOR_IP:=${APP_SSLABS_BITCOIN_CASH_NODE_TOR_IP}}"
export APP_BITCOIN_CASH_NODE_RPC_PORT="${APP_BITCOIN_CASH_NODE_RPC_PORT:=${APP_SSLABS_BITCOIN_CASH_NODE_RPC_PORT}}"
export APP_BITCOIN_CASH_NODE_P2P_PORT="${APP_BITCOIN_CASH_NODE_P2P_PORT:=${APP_SSLABS_BITCOIN_CASH_NODE_P2P_PORT}}"
export APP_BITCOIN_CASH_NODE_ZMQ_HASHBLOCK_PORT="${APP_BITCOIN_CASH_NODE_ZMQ_HASHBLOCK_PORT:=${APP_SSLABS_BITCOIN_CASH_NODE_ZMQ_HASHBLOCK_PORT}}"
export APP_BITCOIN_CASH_NODE_RPC_USER="${APP_BITCOIN_CASH_NODE_RPC_USER:=${APP_SSLABS_BITCOIN_CASH_NODE_RPC_USER}}"
export APP_BITCOIN_CASH_NODE_RPC_PASS="${APP_BITCOIN_CASH_NODE_RPC_PASS:=${APP_SSLABS_BITCOIN_CASH_NODE_RPC_PASS}}"
