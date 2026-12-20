# 1.5.15: LoneStrike Cash Dev runs on either Bitcoin Cash Node: the one from
# the Umbrel App Store, or LoneStrike Labs' (29.1.49 or newer, which stands in
# for it). umbrelOS sources the chosen node's exports.sh before this file, and
# both set the APP_BITCOIN_CASH_NODE_* settings the app reads.
#
# Nothing sets them when the chosen node isn't installed. That's the case right
# after an update from 1.5.14 or older: those ran on LoneStrike Labs' node, the
# update leaves no node chosen, and umbrelOS then looks for the App Store's.
# So when they're unset, they are LoneStrike Labs' node's, the login derived
# from this Umbrel's seed exactly as that app's own exports.sh does: unique to
# each device and never in this repo. The app keeps mining on the node it had.
if [ -z "${APP_BITCOIN_CASH_NODE_NODE_IP:-}" ]; then
  export APP_BITCOIN_CASH_NODE_NODE_IP="sslabs-bitcoin-cash-node_bitcoind_1"
  export APP_BITCOIN_CASH_NODE_RPC_PORT="8332"
  export APP_BITCOIN_CASH_NODE_ZMQ_HASHBLOCK_PORT="28332"
  export APP_BITCOIN_CASH_NODE_RPC_USER="lonestrike"
  export APP_BITCOIN_CASH_NODE_RPC_PASS="$(derive_entropy "sslabs-bitcoin-cash-node-rpc-pass")"
fi
