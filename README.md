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

### `[records]`

| Key        | Description                                        |
|------------|----------------------------------------------------|
| `enable`   | Persist message and transaction totals to a file   |
| `filename` | Records file path, e.g. `records.json`             |

### `[prometheus]`

| Key      | Description                                     |
|----------|-------------------------------------------------|
| `enable` | Serve Prometheus metrics on `127.0.0.1:<port>`  |
| `port`   | Metrics port                                    |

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

## Metrics and records

A broadcast only means the transaction was accepted into the mempool. The mimicker then
watches follower blocks (using the execution results carried by the NewBlock event) and
records each transaction as one of:

* **succeeded**: included and executed with code 0.
* **failed** at stage `checktx` (rejected at broadcast), `deliver` (included but failed
  execution, e.g. an expired IBC client) or `timeout` (not included within 20 blocks).

Transactions that never reach the node (for example, HTTP errors after retries) are logged
but not recorded.

When `[prometheus]` is enabled, the following metrics are exposed:

| Metric | Type | Description |
|---|---|---|
| `transactions_total` | counter | Successfully executed transactions |
| `messages_total{msg_type}` | counter | Messages in successfully executed transactions |
| `failed_transactions_total{stage}` | counter | Failed transactions by stage (`checktx`, `deliver`, `timeout`) |
| `failed_messages_total{msg_type}` | counter | Messages in failed transactions |
| `signer_balances{address}` | gauge | Signer balances in `denom`. Queried for all signers at startup, then for a signer when one of its transactions is included in a block |

When `[records]` is enabled, the records file is saved after every block. It contains:

| Key | Description |
|---|---|
| `total_transactions`, `total_messages`, `messages` | Successful transaction and message counts, messages by type |
| `failed_transactions`, `failed_messages_total`, `failed_messages` | Failed transaction and message counts, messages by type |
| `recent_failures` | The last 100 failed transactions: hash, signer, stage, height, message types and reason |

## Usage

1. Copy `config.toml.example` to `config.toml` and modify the settings
2. Run the mimicker with `python -m src.main`

## Development

```
cosmos-chain-mimicker$ pip install -r requirements-dev.txt
cosmos-chain-mimicker$ ./lint.sh
cosmos-chain-mimicker$ python -m pytest
```
