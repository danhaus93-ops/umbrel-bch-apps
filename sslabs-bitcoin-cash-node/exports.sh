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
