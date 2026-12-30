# LoneStrike Labs: Bitcoin Cash apps for Umbrel

This repository is a community app store for [umbrelOS](https://umbrel.com). It also holds the source for every image those apps run.

| App | Folder | What it is |
| --- | --- | --- |
| Bitcoin Cash Node | `sslabs-bitcoin-cash-node/` | BCHN full node with a status dashboard (`dashboard/`) and an optional Tor sidecar |
| LoneStrike Cash Dev | `sslabs-solostrike-cash/` | LoneStrike Cash's dev and test channel: the zero-fee solo mining pool, asicseer-pool for Stratum V1 plus a Stratum V2 pool fed by a BCHN template provider (`sv2/`) |
| Fulcrum (BCH) | `sslabs-fulcrum/` | Electrum server for wallets, with a small status page (`sslabs-fulcrum/web/`) |
| Bitcoin Cash Explorer | `sslabs-bch-explorer/` | Block explorer (`bch-explorer/`, a fork of mempool) |

Bitcoin Cash Node, LoneStrike Cash (as `lonestrike-cash`), Fulcrum (as `fulcrum-bch`) and the Explorer (as `bch-explorer`) are also in the official Umbrel App Store. New versions of LoneStrike Cash arrive here first, as LoneStrike Cash Dev. It installs next to the App Store's LoneStrike Cash, on its own ports (web 3028, Stratum V1 3335, Stratum V2 33335), and runs on either Bitcoin Cash Node: the App Store's, or this store's, which stands in for it.

📖 **[The LoneStrike Cash manual](https://danhaus93-ops.github.io/solostrike-umbrel/LoneStrike-Cash-Manual.pdf)** (PDF) explains every card, every button and every setting with pictures. Reading on a phone? [This one](https://danhaus93-ops.github.io/solostrike-umbrel/LoneStrike-Cash-Manual-Phone.pdf) has bigger type.

To add this store in umbrelOS, go to **App Store → ⋯ → Community App Stores** and paste `https://github.com/danhaus93-ops/umbrel-bch-apps`.

## Images

GitHub Actions builds every image from this repository and publishes it to `ghcr.io/danhaus93-ops/*`. Each image is tagged with the commit it was built from, and `image-digests.json` records the digests. Third-party source is pinned to a specific commit:
- asicseer-pool: `sslabs-solostrike-cash/pool/Dockerfile`
- SRI `sv2-apps`: `sv2/pool/Dockerfile`

## Security

Please report vulnerabilities privately through this repository's **Security → Report a vulnerability**.

None of these apps takes credentials from this repository. RPC logins, Tor control and database passwords are derived per device from the Umbrel seed (`exports.sh`). Each dashboard asks for its umbrelOS app password before it changes anything.

## License

The code in this repository is licensed under the [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0-only), except where a directory says otherwise:
- `bch-explorer/` is a fork of [mempool](https://github.com/mempool/mempool) and keeps its own notices and license (AGPL-3.0-or-later; see `bch-explorer/LICENSE`).
- Third-party software built into the images, such as Bitcoin Cash Node, asicseer-pool, the Stratum V2 reference implementation, Fulcrum and Tor, stays under its own license.
