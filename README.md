# cosmos-chain-mimicker

🪞 A tool for mimicking transactions from a reference Cosmos chain

The mimicker follows two chains:

* **Leader**: the reference chain (e.g. Cosmos Hub mainnet). Only its CometBFT RPC is read.
* **Follower**: the chain that receives the mimicked transactions (e.g. a testnet).

On every new follower block, the mimicker reads the latest leader block, looks at the
message *types* in each transaction, and broadcasts a transaction with the same message
types to the follower chain. It uses a pool of configured signer accounts and small fixed
amounts. Message contents (amounts, recipients, validators) are not copied.

## Requirements

* Python 3.10+
* Signer accounts on the follower chain, funded with the fee denom, each with a mnemonic file
* Follower CometBFT RPC (with websocket) and REST (LCD) API endpoints
* Leader CometBFT RPC endpoint

No Cosmos binary or keyring is required. Signing and broadcasting are done with [cosmpy](https://github.com/fetchai/cosmpy).

## Installation

```
cosmos-chain-mimicker$ python -m venv .venv
cosmos-chain-mimicker$ source .venv/bin/activate
cosmos-chain-mimicker$ pip install -r requirements.txt
```

## Signer setup

1. Create one file per signer containing its BIP39 mnemonic. Whitespace and newlines are
   ignored. Keys are derived using the standard Cosmos HD path `m/44'/118'/0'/0/0`.
   ```
   cosmos-chain-mimicker$ mkdir -p keys && chmod 700 keys
   cosmos-chain-mimicker$ echo "word1 word2 ... word24" > keys/signer1.mnemonic
   cosmos-chain-mimicker$ chmod 600 keys/signer1.mnemonic
   ```
   `keys/` is gitignored. Never commit mnemonics.
2. List the mnemonic files under `follower.signers` in `config.toml`. The derived addresses
   are printed at startup.
3. Fund every signer address with the fee denom. Some message types need extra setup
   (delegations, authz grants). See [Supported transactions](#supported-transactions).

## Configuration

All settings live in `config.toml`, which is gitignored. Start from the example:

```
cosmos-chain-mimicker$ cp config.toml.example config.toml
```

### `[leader]`

| Key   | Description                                       |
|-------|---------------------------------------------------|
| `rpc` | CometBFT RPC URL of the chain to mimic (required) |

### `[follower]`

| Key         | Description                                                                 | Default   |
|-------------|-----------------------------------------------------------------------------|-----------|
| `rpc`       | CometBFT RPC URL. Its `/websocket` endpoint triggers processing on every new block | required  |
| `api`       | REST (LCD) API URL, used for queries and broadcasting                       | required  |
| `chain_id`  | Chain ID used when signing                                                  | required  |
| `prefix`    | Bech32 account address prefix, e.g. `cosmos`                                | required  |
| `denom`     | Denom used for fees and all message amounts                                 | required  |
| `signers`   | List of mnemonic file paths, one per signer                                 | required  |
| `gas_price` | Gas price in `denom`. The fee is `gas_limit * gas_price`                    | `0.005`   |
| `gas_limit` | Gas limit set on every transaction                                          | `1000000` |

### `[ibc]` (optional, needed for `MsgTransfer`)

| Key         | Description                               |
|-------------|-------------------------------------------|
| `recipient` | Receiver address on the counterparty chain |
| `channel`   | Source channel on the follower chain      |

### `[wasm]` (optional, needed for `MsgExecuteContract`)

| Key        | Description                                                      |
|------------|------------------------------------------------------------------|
| `contract` | Contract address                                                 |
| `command`  | Execute message as a JSON string, e.g. `'{"increment": {}}'`     |

### `[authz]` (optional, needed for `MsgExec`)

One entry per grant, `"<grantee address>" = "<granter address>"`. Grantees must be configured
signers. The granter must have granted the grantee a
`/cosmos.distribution.v1beta1.MsgWithdrawDelegatorReward` authorization and must have at least
one delegation.

### `[prometheus]`

| Key      | Description                                                     | Default     |
|----------|-----------------------------------------------------------------|-------------|
| `enable` | Serve Prometheus metrics on `<addr>:<port>`                     | `false`     |
| `port`   | Port for metrics and `/health`                                  | `8000`      |
| `addr`   | Bind address for metrics and `/health`. Use `0.0.0.0` in a container | `127.0.0.1` |

### `[health]`

| Key             | Description                                                                 | Default |
|-----------------|-----------------------------------------------------------------------------|---------|
| `enable`        | Serve `GET /health` on the `[prometheus]` `addr`/`port`, even if metrics are disabled | `true`  |
| `max_block_age` | Seconds since the last follower block before `/health` returns 503          | `120`   |

## Supported transactions

Leader message types not listed here (including Gaia liquid staking messages) are ignored.
If a leader transaction contains no supported messages, it is skipped.

| Leader message type | Mimicked as | Preconditions |
|---|---|---|
| `/cosmos.bank.v1beta1.MsgSend` | Send 1 `denom` to another signer | — |
| `/cosmos.bank.v1beta1.MsgMultiSend` | Send 1 `denom` to every signer | — |
| `/cosmos.staking.v1beta1.MsgDelegate` | Delegate 5 `denom` to a random bonded validator | — |
| `/cosmos.staking.v1beta1.MsgBeginRedelegate` | Redelegate 1 `denom` from one of the signer's delegations to another bonded validator | Signer has a delegation that isn't the destination of an in-progress redelegation. Subject to the staking cap |
| `/cosmos.staking.v1beta1.MsgUndelegate` | Undelegate 1 `denom` from one of the signer's delegations | Signer has a delegation. Subject to the staking cap |
| `/cosmos.distribution.v1beta1.MsgWithdrawDelegatorReward` | Withdraw rewards from one of the signer's delegations | Signer has a delegation |
| `/cosmos.gov.v1.MsgVote`, `/cosmos.gov.v1beta1.MsgVote` | Vote yes (gov v1) on a random proposal | A proposal is in its voting period |
| `/cosmwasm.wasm.v1.MsgExecuteContract` | Execute `wasm.command` on `wasm.contract` | `[wasm]` configured |
| `/cosmos.authz.v1beta1.MsgExec` | Exec 1–5 `MsgWithdrawDelegatorReward` on behalf of the granter | Signer is an `[authz]` grantee |
| `/ibc.applications.transfer.v1.MsgTransfer` | Transfer 1 `denom` to `ibc.recipient` over `ibc.channel`, timing out after 1 hour | `[ibc]` configured |

### Staking cap

Each signer can have at most `max_entries` pending unbonding **plus** redelegation entries in
total. `max_entries` is read once at startup from the follower chain's staking params (7 by default). Pending
entries are counted from the chain itself, so the cap survives restarts. When an entry
reaches the end of the unbonding period, its slot becomes available again.

### Signer selection

Signers are used least-recently-used first, across blocks, so transactions are spread evenly
among them. Each signer signs at most one transaction per follower block. When a signer
can't build a transaction (for example, it has no delegation or has hit the staking cap), the
next signer is tried. Mimicked transactions per block are therefore capped at the number of
signers.

## Metrics

A broadcast only means the transaction was accepted into the mempool. The mimicker then
watches follower blocks (using the execution results carried by the NewBlock event) and
counts each transaction as one of:

* **succeeded**: included and executed with code 0.
* **failed** at stage `checktx` (rejected at broadcast), `deliver` (included but failed
  execution, e.g. an expired IBC client) or `timeout` (not included within 20 blocks).

Every outcome is logged. Failure log lines include the tx hash, signer, stage, height,
message types and reason. Transactions that never reach the node (for example, HTTP errors
after retries) are logged but not counted.

When `[prometheus]` is enabled, the following metrics are exposed:

| Metric | Type | Description |
|---|---|---|
| `transactions_total` | counter | Successfully executed transactions |
| `messages_total{msg_type}` | counter | Messages in successfully executed transactions |
| `failed_transactions_total{stage}` | counter | Failed transactions by stage (`checktx`, `deliver`, `timeout`) |
| `failed_messages_total{msg_type}` | counter | Messages in failed transactions |
| `signer_balances{address}` | gauge | Signer balances in `denom`. Queried for all signers at startup, then for a signer when one of its transactions is included in a block |

## Usage

1. Copy `config.toml.example` to `config.toml` and modify the settings
2. Run the mimicker with `python -m src.main`

The config file path can be overridden with the `MIMICKER_CONFIG` environment variable
(default `config.toml`). To run in a container or on Kubernetes, see [Deployment](#deployment).

## Deployment

The mimicker is meant to run on Kubernetes, deployed by Argo CD from a separate GitOps
repo. This repo only provides the image. The manifests live in the GitOps repo.

### Image

The *Build and push Docker image* workflow publishes the image to
`ghcr.io/hyphacoop/cosmos-chain-mimicker` when a `v*` tag is pushed, or when it is run
manually from the Actions tab (on any branch):

| Tag | Published on |
|---|---|
| `<major>.<minor>.<patch>`, `<major>.<minor>` | `v*` tags in semver form, e.g. `v1.2.3` |
| `sha-<short sha>` | every run |
| `main` | manual runs on `main` |

To release, tag and push:
```
git tag v1.2.3
git push origin v1.2.3
```

Pin a `sha-` or version tag in the GitOps repo. If the GHCR package is private, the
cluster needs an image pull secret.

### Signer mnemonics

Mnemonics are provided as a Kubernetes Secret with one key per signer.

1. Create the mnemonic files locally as described in [Signer setup](#signer-setup).
2. Create the Secret **before the first Argo CD sync**. Until it exists, the pod stays in
   `ContainerCreating`:
   ```
   kubectl create namespace mimicker
   kubectl -n mimicker create secret generic mimicker-signers \
     --from-file=signer1=keys/signer1.mnemonic \
     --from-file=signer2=keys/signer2.mnemonic \
     --from-file=signer3=keys/signer3.mnemonic
   ```
   The key names (`signer1`, …) become filenames when the Secret is mounted.
3. Mount the Secret read-only at `/etc/mimicker/keys`, and list one path per key in
   `follower.signers`:
   ```toml
   signers = [
     "/etc/mimicker/keys/signer1",
     "/etc/mimicker/keys/signer2",
     "/etc/mimicker/keys/signer3",
   ]
   ```
   The Secret's key names and the paths in the config must match.
4. The derived signer addresses are printed in the pod logs at startup (`kubectl logs`).
   Fund them as described in [Signer setup](#signer-setup).

To add, remove or rotate a signer, re-apply the Secret and restart the pod. Signers are
loaded only at startup, so a Secret change alone does not take effect:
```
kubectl -n mimicker create secret generic mimicker-signers \
  --from-file=signer1=keys/signer1.mnemonic ... \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n mimicker rollout restart deployment/<name>
```
If keys were added or removed, update `follower.signers` in the config as well.

Argo CD doesn't track this Secret, so it won't prune or overwrite it. Later, the same
Secret can be produced by External Secrets Operator, Sealed Secrets or SOPS without
changing the Deployment.

### Container contract

What the manifests in the GitOps repo need to provide:

* **Config:** the app reads `config.toml` from `MIMICKER_CONFIG`, which defaults to
  `/etc/mimicker/config.toml` in the image. Mount a ConfigMap with a `config.toml` key at
  `/etc/mimicker`. In a container, set `[prometheus] addr = "0.0.0.0"` and signer paths
  under `/etc/mimicker/keys/`.
* **Mnemonics:** mount the Secret read-only at `/etc/mimicker/keys` (see above).
* **Restarts:** config and signers are read once at startup, so changes need a pod
  restart. A Kustomize `configMapGenerator` can do this automatically for config changes.
* **One replica, `Recreate` strategy:** two pods signing with the same accounts would
  collide on account sequence numbers.
* **Security:** the process runs as UID/GID 1000 and writes nothing to disk, so
  `runAsNonRoot` and `readOnlyRootFilesystem` work. Set `fsGroup: 1000` so the mounted
  mnemonics are readable.
* **Metrics:** served on port 8000 (or the configured `port`) when `[prometheus]` is
  enabled.
* **Health:** `GET /health` on the same port returns 200 while a follower block was
  handled within `[health] max_block_age` seconds (default 120), and 503 otherwise,
  including when no block has arrived that long after startup. It is served even when
  metrics are disabled. Use it as a liveness probe so a stalled websocket restarts the
  pod. It is not meant as a readiness probe, since the pod serves no traffic:
  ```yaml
  livenessProbe:
    httpGet:
      path: /health
      port: 8000
    initialDelaySeconds: 60
    periodSeconds: 30
  ```

### Local container run

To run the container without Kubernetes, build the image from this repo:
```
cosmos-chain-mimicker$ docker build -t cosmos-chain-mimicker .
```
Set the signer paths in `config.toml` to `/etc/mimicker/keys/signerN.mnemonic`. The
mnemonic files must be readable by UID 1000. Then run:
```
cosmos-chain-mimicker$ docker run --rm --read-only -p 127.0.0.1:8000:8000 \
  -v ./config.toml:/etc/mimicker/config.toml:ro \
  -v ./keys:/etc/mimicker/keys:ro \
  cosmos-chain-mimicker
```
To run a published image instead, replace `cosmos-chain-mimicker` with
`ghcr.io/hyphacoop/cosmos-chain-mimicker:<tag>`.

## Development

```
cosmos-chain-mimicker$ pip install -r requirements-dev.txt
cosmos-chain-mimicker$ ./lint.sh
cosmos-chain-mimicker$ python -m pytest
```
