<p align="center">
  <a href="https://bchexplorer.cash/">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="docs/wordmark-dark.svg">
      <img src="docs/wordmark-light.svg" alt="BCH Explorer" width="430">
    </picture>
  </a>
</p>

<p align="center">An open-source Bitcoin Cash block explorer, live mempool visualizer and API.</p>

<p align="center">
  <a href="https://bchexplorer.cash/"><strong>bchexplorer.cash</strong></a> &nbsp; | &nbsp;
  <a href="https://bchexplorer.cash/graphs">Graphs</a> &nbsp; | &nbsp;
  <a href="https://bchexplorer.cash/docs/api/rest">API docs</a> &nbsp; | &nbsp;
  <a href="#run-your-own-explorer">Self-host</a> &nbsp; | &nbsp;
  <a href="#development">Development</a> &nbsp; | &nbsp;
  <a href="#support-bch-explorer">Donate</a>
</p>

[![BCH mining dashboard with recent blocks, pool distribution, hashrate and difficulty](docs/mining.png)](https://bchexplorer.cash/mining)

## Key features

- Check **transaction confirmations**, address balances and payment history.
- Inspect **CashTokens**, including fungible tokens and NFTs.
- Watch the **live mempool** by fee rate and track incoming transaction volume.
- Compare **mining pools**, hashrate and difficulty on the [mining dashboard](https://bchexplorer.cash/mining).
- Explore [historical graphs](https://bchexplorer.cash/graphs) for block sizes, fees, rewards and BCH prices.
- Preview, test or broadcast **transactions** and convert between legacy addresses and CashAddr.
- Use **mainnet, Chipnet and Testnet4**, with optional Scalenet support on self-hosted instances.
- Query the [REST API](https://bchexplorer.cash/docs/api/rest) or stream [WebSocket updates](https://bchexplorer.cash/docs/api/websocket).

<details>
  <summary>More graphs to explore</summary>

- [Pool dominance](https://bchexplorer.cash/graphs/mining/pools-dominance) shows how each pool’s share of mined blocks changes over time.
- [Block fees vs. subsidy](https://bchexplorer.cash/graphs/mining/block-fees-subsidy) compares the two sources of miner revenue.
- [Difficulty adjustment deviation](https://bchexplorer.cash/graphs/mining/asert-deviation) shows deviation relative to the first block in the selected period.
- [UTXO set size](https://bchexplorer.cash/graphs/mining/utxo-size) tracks changes in unspent transaction outputs.

</details>

## Run your own explorer

- **[Docker Compose](./docker/README.md)** runs the frontend, backend and MariaDB.
  Run Bitcoin Cash Node separately and add an Electrum server for address lookups.
- **[Umbrel App Store](https://apps.umbrel.com/app/bch-explorer)** offers an umbrelOS
  package maintained by LoneStrike Labs. It uses the Bitcoin Cash Node and Fulcrum (BCH) apps.
- **[Production deployment](./production/README.md)** describes the infrastructure
  and configuration behind the hosted explorer.

## Development

See the [backend](./backend/README.md), [frontend](./frontend/README.md), and
[Rust add-on](./rust/gbt/README.md) guides for build and test commands.
Help improve translations through [Localazy](https://localazy.com/p/bch-explorer).

## Support BCH Explorer

Donations help keep [bchexplorer.cash](https://bchexplorer.cash) online and fund continued development.

**Donate BCH** to `bitcoincash:qzqmakefvntudp0fv7sunt5fjxdswlxv2yhezq7pdl` or
choose one of the [other donation options](https://melroy.org/donate.html).

## License

BCH Explorer is maintained by Melroy van den Berg and licensed under the
[GNU AGPL v3](COPYING.md) or a later version approved as specified in [LICENSE](LICENSE).
