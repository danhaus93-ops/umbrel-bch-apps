# Docker Installation

Docker Compose runs the BCH Explorer frontend, backend, and MariaDB. Provide a
synced Bitcoin Cash Node (BCHN) and, for address lookups, an Electrum server such
as [Fulcrum](https://github.com/cculianu/Fulcrum).

- [Building images](#building-images)
- [Database and persistent storage](#database-and-persistent-storage)
- [Configure Bitcoin Cash Node](#configure-bitcoin-cash-node)
- [Configure Electrum](#configure-electrum)
- [Start the explorer](#start-the-explorer)
- [Further configuration](#further-configuration)

## Building images

Run these commands from the repository root to build both images from source.
`--load` imports them into Docker’s local image store.

```bash
./docker/init.sh

docker buildx build --load \
  --build-context backend=./backend \
  --build-context rustgbt=./rust \
  -t bch-backend ./backend

docker buildx build --load -t bch-frontend ./frontend
```

To package existing CI output, extract the `validate-build-backend` and
`validate-build-frontend` artifacts at the repository root, preserving symlinks.
Run `./docker/init.sh` from the root before building the images with those artifacts.

```bash
docker buildx build --load \
  --build-arg BUILD_INPUT=artifacts \
  --build-context build-artifacts=./backend/package \
  -t bch-backend ./backend

docker buildx build --load \
  --build-arg BUILD_INPUT=artifacts \
  --build-context build-artifacts=./frontend/dist/explorer/browser \
  -t bch-frontend ./frontend
```

These examples create local `bch-backend` and `bch-frontend` images. The supplied
Compose file uses published registry images; change each service's `image` setting
to the corresponding local tag if you want to deploy your own build.

The deployment instructions below assume you are in the `docker/` directory. From
the repository root, first run `cd docker`.

## Database and persistent storage

The bundled database uses TCP on the private Compose network. Set
`DATABASE_PASSWORD` and `DATABASE_ROOT_PASSWORD` in a local `.env` file beside
`docker-compose.yml` before deployment. The application password is shared by
the backend and database; the root password is separate.
Changing these variables does not change passwords in an existing database.

Compose pins MariaDB 11.8. Use a data directory from a compatible MariaDB version.
Back up the database before changing versions.

The MariaDB entrypoint prepares `./mysql/data` ownership before running as its
own database user. The backend runs as UID/GID 1000, so prepare its cache directory
from this directory before starting the stack:

```bash
sudo install -d -o 1000 -g 1000 data
```

For an external database over a Unix socket, mount the socket directory into the
backend and set `DATABASE_SOCKET` to the socket path inside the container. Set
`DATABASE_DATABASE`, `DATABASE_USERNAME`, and `DATABASE_PASSWORD` for that server.
The backend user needs permission to access the socket. If you remove the bundled
database, set the backend command to `./start.sh` and the frontend command to
`["nginx", "-g", "daemon off;"]`. Both supplied commands wait for the bundled
database on TCP port 3306.

## Configure Bitcoin Cash Node

Start with the included [Compose file](./docker-compose.yml). On the BCHN host,
enable the transaction index and RPC in `bitcoin.conf`.

```ini
txindex=1
server=1
rpcuser=explorer
rpcpassword=replace-with-your-rpc-password
```

Set `CORE_RPC_HOST` and `CORE_RPC_PORT` to the RPC address reachable from the
backend container. The Compose file uses `172.27.0.1:8332` as an example. Configure
BCHN to listen on that interface and allow the backend container’s network, then
set `CORE_RPC_USERNAME` and `CORE_RPC_PASSWORD` to match `bitcoin.conf`.

For a BCHN-only setup, set `EXPLORER_BACKEND: "none"` on `bch-explorer-api`.
For address lookups, configure Electrum before starting the stack.

## Configure Electrum

With a synced Electrum server, set these values under
`services.bch-explorer-api.environment` in `docker-compose.yml`.

```yaml
EXPLORER_BACKEND: "electrum"
ELECTRUM_HOST: "172.27.0.1"
ELECTRUM_PORT: "50001"
ELECTRUM_TLS_ENABLED: "false"
```

Use the host and port reachable from the container. Enable TLS when using the
server’s TLS listener. The image defaults to port `50001` with TLS off.

## Start the explorer

Once BCHN is synced and the backend is configured, start the stack from `docker/`.

```bash
docker compose up -d
```

The supplied Compose file serves the explorer at <http://localhost>.

## Further configuration

Set backend overrides under `services.bch-explorer-api.environment` and recreate
the backend container to apply them. The [startup script](./backend/start.sh)
defines the supported variables and Docker defaults. The
[configuration template](./backend/explorer-config-template.json) shows how they
map to `explorer-config.json`. The [Compose file](./docker-compose.yml) overrides
some image defaults, including the node and database hosts and block indexing depth.

### Backend configuration examples

Each pair shows the image defaults in `explorer-config.json` and the matching
entries in `docker-compose.yml`. Copy only the variables you want to change
into the existing `bch-explorer-api` environment. In particular, keep the node
and database addresses from your Compose setup unless you intend to change them.

#### Explorer

```json
{
  "EXPLORER": {
    "NETWORK": "mainnet",
    "BACKEND": "electrum",
    "ENABLED": true,
    "OFFICIAL": false,
    "HTTP_PORT": 8999,
    "SPAWN_CLUSTER_PROCS": 0,
    "UNIX_SOCKET_PATH": "",
    "API_URL_PREFIX": "/api/v1/",
    "POLL_RATE_MS": 2000,
    "CACHE_DIR": "./cache",
    "CACHE_ENABLED": true,
    "CLEAR_PROTECTION_MINUTES": 20,
    "RECOMMENDED_FEE_PERCENTILE": 50,
    "MIN_BLOCK_SIZE_UNITS": 32000000,
    "INITIAL_BLOCKS_AMOUNT": 8,
    "MEMPOOL_BLOCKS_AMOUNT": 1,
    "USE_SECOND_NODE_FOR_MINFEE": false,
    "EXTERNAL_ASSETS": [],
    "EXTERNAL_MAX_RETRY": 1,
    "EXTERNAL_RETRY_INTERVAL": 0,
    "USER_AGENT": "explorer",
    "STDOUT_LOG_MIN_PRIORITY": "info",
    "INDEXING_BLOCKS_AMOUNT": 11000,
    "BLOCKS_SUMMARIES_INDEXING": false,
    "GOGGLES_INDEXING": false,
    "BLOCK_SUMMARIES_PREVOUT_CACHE": false,
    "AUTOMATIC_POOLS_UPDATE": true,
    "AUDIT": false,
    "RUST_GBT": true,
    "LIMIT_GBT": false,
    "MAX_BLOCKS_BULK_QUERY": 0,
    "DISK_CACHE_BLOCK_INTERVAL": 6,
    "POOLS_JSON_TREE_URL": "https://api.github.com/repos/BitcoinCash1/mining-pools/git/trees/main",
    "POOLS_JSON_URL": "https://raw.githubusercontent.com/BitcoinCash1/mining-pools/main/pools-v2.json",
    "POOLS_UPDATE_DELAY": 604800,
    "POOLS_SOURCE": "github",
    "PRICE_UPDATES_PER_HOUR": 1,
    "MAX_TRACKED_ADDRESSES": 1,
    "MAX_BUFFERED_AMOUNT": 15000000,
    "MAX_MESSAGE_SIZE": 100000,
    "MAX_TRACKED_TXS": 500,
    "MSG_RATE_LIMIT": 200,
    "MSG_RATE_WINDOW": 10000,
    "MAX_OUTSPENDS_OUTPUTS": 0
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      EXPLORER_NETWORK: "mainnet"
      EXPLORER_BACKEND: "electrum"
      EXPLORER_ENABLED: "true"
      EXPLORER_OFFICIAL: "false"
      BACKEND_HTTP_PORT: "8999"
      EXPLORER_SPAWN_CLUSTER_PROCS: "0"
      EXPLORER_UNIX_SOCKET_PATH: ""
      EXPLORER_API_URL_PREFIX: "/api/v1/"
      EXPLORER_POLL_RATE_MS: "2000"
      EXPLORER_CACHE_DIR: "./cache"
      EXPLORER_CACHE_ENABLED: "true"
      EXPLORER_CLEAR_PROTECTION_MINUTES: "20"
      EXPLORER_RECOMMENDED_FEE_PERCENTILE: "50"
      EXPLORER_MIN_BLOCK_SIZE_UNITS: "32000000"
      EXPLORER_INITIAL_BLOCKS_AMOUNT: "8"
      EXPLORER_MEMPOOL_BLOCKS_AMOUNT: "1"
      EXPLORER_USE_SECOND_NODE_FOR_MINFEE: "false"
      EXPLORER_EXTERNAL_ASSETS: "[]"
      EXPLORER_EXTERNAL_MAX_RETRY: "1"
      EXPLORER_EXTERNAL_RETRY_INTERVAL: "0"
      EXPLORER_USER_AGENT: "explorer"
      EXPLORER_STDOUT_LOG_MIN_PRIORITY: "info"
      EXPLORER_INDEXING_BLOCKS_AMOUNT: "11000"
      EXPLORER_BLOCKS_SUMMARIES_INDEXING: "false"
      EXPLORER_GOGGLES_INDEXING: "false"
      EXPLORER_BLOCK_SUMMARIES_PREVOUT_CACHE: "false"
      EXPLORER_AUTOMATIC_POOLS_UPDATE: "true"
      EXPLORER_AUDIT: "false"
      EXPLORER_RUST_GBT: "true"
      EXPLORER_LIMIT_GBT: "false"
      EXPLORER_MAX_BLOCKS_BULK_QUERY: "0"
      EXPLORER_DISK_CACHE_BLOCK_INTERVAL: "6"
      EXPLORER_POOLS_JSON_TREE_URL: "https://api.github.com/repos/BitcoinCash1/mining-pools/git/trees/main"
      EXPLORER_POOLS_JSON_URL: "https://raw.githubusercontent.com/BitcoinCash1/mining-pools/main/pools-v2.json"
      EXPLORER_POOLS_UPDATE_DELAY: "604800"
      EXPLORER_POOLS_SOURCE: "github"
      EXPLORER_PRICE_UPDATES_PER_HOUR: "1"
      EXPLORER_MAX_TRACKED_ADDRESSES: "1"
      EXPLORER_MAX_BUFFERED_AMOUNT: "15000000"
      EXPLORER_MAX_MESSAGE_SIZE: "100000"
      EXPLORER_MAX_TRACKED_TXS: "500"
      EXPLORER_MSG_RATE_LIMIT: "200"
      EXPLORER_MSG_RATE_WINDOW: "10000"
      EXPLORER_MAX_OUTSPENDS_OUTPUTS: "0"
```

#### Bitcoin Cash Node RPC

```json
{
  "CORE_RPC": {
    "HOST": "127.0.0.1",
    "PORT": 8332,
    "USERNAME": "explorer",
    "PASSWORD": "explorer",
    "TIMEOUT": 60000,
    "COOKIE": false,
    "COOKIE_PATH": "",
    "DEBUG_LOG_PATH": ""
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      CORE_RPC_HOST: "127.0.0.1"
      CORE_RPC_PORT: "8332"
      CORE_RPC_USERNAME: "explorer"
      CORE_RPC_PASSWORD: "explorer"
      CORE_RPC_TIMEOUT: "60000"
      CORE_RPC_COOKIE: "false"
      CORE_RPC_COOKIE_PATH: ""
      CORE_RPC_DEBUG_LOG_PATH: ""
```

#### Electrum

```json
{
  "ELECTRUM": {
    "HOST": "127.0.0.1",
    "PORT": 50001,
    "TLS_ENABLED": false
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      ELECTRUM_HOST: "127.0.0.1"
      ELECTRUM_PORT: "50001"
      ELECTRUM_TLS_ENABLED: "false"
```

#### Secondary node RPC

```json
{
  "SECOND_CORE_RPC": {
    "HOST": "127.0.0.1",
    "PORT": 8332,
    "USERNAME": "explorer",
    "PASSWORD": "explorer",
    "TIMEOUT": 60000,
    "COOKIE": false,
    "COOKIE_PATH": ""
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      SECOND_CORE_RPC_HOST: "127.0.0.1"
      SECOND_CORE_RPC_PORT: "8332"
      SECOND_CORE_RPC_USERNAME: "explorer"
      SECOND_CORE_RPC_PASSWORD: "explorer"
      SECOND_CORE_RPC_TIMEOUT: "60000"
      SECOND_CORE_RPC_COOKIE: "false"
      SECOND_CORE_RPC_COOKIE_PATH: ""
```

#### Database

```json
{
  "DATABASE": {
    "ENABLED": true,
    "HOST": "127.0.0.1",
    "SOCKET": "",
    "PORT": 3306,
    "DATABASE": "explorer",
    "USERNAME": "explorer",
    "PASSWORD": "explorer",
    "TIMEOUT": 180000,
    "PID_DIR": "",
    "POOL_SIZE": 100
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      DATABASE_ENABLED: "true"
      DATABASE_HOST: "127.0.0.1"
      DATABASE_SOCKET: ""
      DATABASE_PORT: "3306"
      DATABASE_DATABASE: "explorer"
      DATABASE_USERNAME: "explorer"
      DATABASE_PASSWORD: "explorer"
      DATABASE_TIMEOUT: "180000"
      DATABASE_PID_DIR: ""
      DATABASE_POOL_SIZE: "100"
```

#### Syslog

```json
{
  "SYSLOG": {
    "ENABLED": false,
    "HOST": "127.0.0.1",
    "PORT": 514,
    "MIN_PRIORITY": "info",
    "FACILITY": "local7"
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      SYSLOG_ENABLED: "false"
      SYSLOG_HOST: "127.0.0.1"
      SYSLOG_PORT: "514"
      SYSLOG_MIN_PRIORITY: "info"
      SYSLOG_FACILITY: "local7"
```

#### Statistics

```json
{
  "STATISTICS": {
    "ENABLED": true,
    "TX_PER_SECOND_SAMPLE_PERIOD": 150
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      STATISTICS_ENABLED: "true"
      STATISTICS_TX_PER_SECOND_SAMPLE_PERIOD: "150"
```

#### SOCKS5 proxy

```json
{
  "SOCKS5PROXY": {
    "ENABLED": false,
    "USE_ONION": true,
    "HOST": "localhost",
    "PORT": "9050",
    "USERNAME": "",
    "PASSWORD": ""
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      SOCKS5PROXY_ENABLED: "false"
      SOCKS5PROXY_USE_ONION: "true"
      SOCKS5PROXY_HOST: "localhost"
      SOCKS5PROXY_PORT: "9050"
      SOCKS5PROXY_USERNAME: ""
      SOCKS5PROXY_PASSWORD: ""
```

#### External data server

```json
{
  "EXTERNAL_DATA_SERVER": {
    "EXPLORER_API": "https://bchexplorer.cash/api/v1",
    "EXPLORER_ONION": "http://someuniondomain.onion/api/v1"
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      EXTERNAL_DATA_SERVER_EXPLORER_API: "https://bchexplorer.cash/api/v1"
      EXTERNAL_DATA_SERVER_EXPLORER_ONION: "http://someuniondomain.onion/api/v1"
```

#### Replication

```json
{
  "REPLICATION": {
    "ENABLED": false,
    "AUDIT": false,
    "AUDIT_START_HEIGHT": 774000,
    "STATISTICS": false,
    "STATISTICS_START_TIME": 1481932800,
    "SERVERS": []
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      REPLICATION_ENABLED: "false"
      REPLICATION_AUDIT: "false"
      REPLICATION_AUDIT_START_HEIGHT: "774000"
      REPLICATION_STATISTICS: "false"
      REPLICATION_STATISTICS_START_TIME: "1481932800"
      REPLICATION_SERVERS: "[]"
```

#### Explorer services

```json
{
  "MELROY_EXPLORER_SERVICES": {
    "API": "https://bchexplorer.cash/api/v1/services"
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      MELROY_EXPLORER_SERVICES_API: "https://bchexplorer.cash/api/v1/services"
```

#### Stratum

```json
{
  "STRATUM": {
    "ENABLED": false,
    "API": "http://localhost:1234"
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      STRATUM_ENABLED: "false"
      STRATUM_API: "http://localhost:1234"
```

#### Valkey

```json
{
  "VALKEY": {
    "ENABLED": false,
    "UNIX_SOCKET_PATH": "",
    "BATCH_QUERY_BASE_SIZE": 5000
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      VALKEY_ENABLED: "false"
      VALKEY_UNIX_SOCKET_PATH: ""
      VALKEY_BATCH_QUERY_BASE_SIZE: "5000"
```

#### Fiat prices

```json
{
  "FIAT_PRICE": {
    "ENABLED": true,
    "PAID": false,
    "API_KEY": ""
  }
}
```

```yaml
services:
  bch-explorer-api:
    environment:
      FIAT_PRICE_ENABLED: "true"
      FIAT_PRICE_PAID: "false"
      FIAT_PRICE_API_KEY: ""
```

### Mining pool data

Docker uses the GitHub mining pool list by default. To use GitLab, set both pool
URLs and the source together.

```yaml
EXPLORER_POOLS_JSON_URL: "https://gitlab.melroy.org/bitcoincash/mining-pools/-/raw/main/pools-v2.json"
EXPLORER_POOLS_JSON_TREE_URL: "https://gitlab.melroy.org/api/v4/projects/199/repository/tree"
EXPLORER_POOLS_SOURCE: "gitlab"
```

### Historical summary reindexing cache

To reduce repeated BCHN parent-transaction RPC requests while rebuilding block
summaries, enable the optional cache on the backend service:

```yaml
services:
  bch-explorer-api:
    environment:
      EXPLORER_BLOCK_SUMMARIES_PREVOUT_CACHE: "true"
```

The backend setting is `EXPLORER.BLOCK_SUMMARIES_PREVOUT_CACHE` and defaults to
`false`. Recreate the backend container after changing the value. To turn the
cache off after backfilling, set the variable to `"false"` and recreate the container.

The summary indexer caches referenced outputs from confirmed parent transactions
used more than once in a block. It clears the cache after each block, even on
failure. Per block, it tracks up to 4,096 candidate parent IDs and 32,768 outpoints
and retains outputs for up to 1,024 parents. The 8 MiB limit measures the
serialized size of cached outputs. Actual backend memory use can be higher.

### WebSocket limits

| Environment variable           | What it controls                                               |          Default |
| ------------------------------ | -------------------------------------------------------------- | ---------------: |
| `EXPLORER_MAX_BUFFERED_AMOUNT` | Queued outgoing bytes per connection, checked before each send | 15,000,000 bytes |
| `EXPLORER_MAX_MESSAGE_SIZE`    | Incoming message size                                          |    100,000 bytes |
| `EXPLORER_MAX_TRACKED_TXS`     | Transaction IDs per tracking request                           |              500 |
| `EXPLORER_MSG_RATE_LIMIT`      | Incoming messages per connection per rate window               |              200 |
| `EXPLORER_MSG_RATE_WINDOW`     | Rolling rate window                                            |        10,000 ms |

### Public outspends limit

`EXPLORER_MAX_OUTSPENDS_OUTPUTS` caps the total outputs across all transactions
in a public outspends request. The default `0` allows any output count. For
example, `100000` allows up to 100,000 outputs per request. Requests above the
cap return HTTP 400. Internal calls are exempt from this setting.
