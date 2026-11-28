"""
Mimics transactions from one chain into another.
See config.toml for required settings.
"""
import asyncio
import json
import logging
import os
import threading
from collections import deque

import requests
import toml
import websockets
from cosmpy.aerial.exceptions import BroadcastError
from prometheus_client import start_http_server, Counter, Gauge

from src import utils, utils_tx
from src.chain_client import ChainClient
from src.message_adapter import MessageAdapter
from src.signers import load_signers
from src.tx_tracker import PendingTx, TxOutcome, TxTracker

REQUIRED_FOLLOWER_KEYS = ('rpc', 'api', 'chain_id',
                          'prefix', 'denom', 'signers')
RECENT_FAILURES = 100  # failed txs kept in the records file
WS_MAX_MESSAGE_BYTES = 64 * 1024 * 1024  # NewBlock events carry whole blocks


def new_records() -> dict:
    """
    Empty records. Successful counts only include transactions that executed
    successfully on the follower chain.
    """
    return {
        'total_messages': 0,
        'total_transactions': 0,
        'messages': {},
        'failed_messages_total': 0,
        'failed_transactions': 0,
        'failed_messages': {},
        'recent_failures': [],
    }


def count_types(counts: dict, msg_types: list):
    """
    Increments per-type message counts.
    """
    for msg_type in msg_types:
        counts[msg_type] = counts.get(msg_type, 0) + 1


def select_signer(queue: deque, used: set, supported_count: int, build):
    """
    Picks the signer for a transaction, least recently used first.

    queue: signer addresses ordered from least to most recently used.
    used: signers that already signed a transaction this block (skipped).
    build: callable(signer) -> (msgs, state).

    The first signer that can build every supported message wins; otherwise the
    signer that built the most messages. The chosen signer is moved to the back
    of the queue. Returns (signer, msgs, state), or None if no signer could build
    any message.
    """
    best = None
    best_count = 0
    for signer in list(queue):
        if signer in used:
            continue
        msgs, state = build(signer)
        if len(msgs) > best_count:
            best = (signer, msgs, state)
            best_count = len(msgs)
            if best_count == supported_count:
                break
    if best is not None:
        queue.remove(best[0])
        queue.append(best[0])
    return best


def load_config(filename: str) -> dict:
    """
    Loads and validates settings. ibc, wasm and authz sections are optional.
    """
    config = toml.load(filename)
    missing = [
        key for key in REQUIRED_FOLLOWER_KEYS if key not in config.get('follower', {})]
    if 'rpc' not in config.get('leader', {}):
        missing.append('leader.rpc')
    if missing:
        raise ValueError(f'Missing config keys: {", ".join(missing)}')
    if not config['follower']['signers']:
        raise ValueError('At least one signer must be configured')
    for section in ('ibc', 'wasm', 'authz'):
        config.setdefault(section, {})
    config.setdefault('records', {'enable': False})
    config.setdefault('prometheus', {'enable': False})
    return config


def websocket_url(url_rpc: str) -> str:
    """
    Converts an http(s) RPC URL into its websocket endpoint.
    """
    if url_rpc.startswith('https://'):
        url_rpc = 'wss://' + url_rpc.removeprefix('https://')
    elif url_rpc.startswith('http://'):
        url_rpc = 'ws://' + url_rpc.removeprefix('http://')
    return url_rpc.rstrip('/') + '/websocket'


class ChainMimicker():
    """
    Mimics transactions by reviewing each message in a block.
    """

    def __init__(self, config_file: str = 'config.toml'):
        logging.basicConfig(
            filename=None,
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        self.config = load_config(config_file)
        follower = self.config['follower']

        signers = load_signers(follower['signers'], follower['prefix'])
        self.signers = {signer.address: signer for signer in signers}
        self.signer_queue = deque(self.signers)
        logging.info('Loaded signers: %s', ', '.join(self.signers))
        for grantee in self.config['authz']:
            if grantee not in self.signers:
                logging.warning(
                    'authz grantee %s is not a configured signer', grantee)

        self.chain = ChainClient(follower)
        max_entries = self.chain.max_entries()  # staking param, read once at startup
        logging.info('Staking max_entries cap per signer: %s', max_entries)
        self.msg_adapter = MessageAdapter(
            self.config, self.chain, list(self.signers), max_entries)
        self.tracker = TxTracker()
        self.last_leader_height = 0
        self.follower_height = 0

        self.counter_messages = Counter(
            'messages', 'Messages in successfully executed transactions', ['msg_type'])
        self.counter_transactions = Counter(
            'transactions', 'Successfully executed transactions')
        self.counter_failed_messages = Counter(
            'failed_messages', 'Messages in failed transactions', ['msg_type'])
        self.counter_failed_transactions = Counter(
            'failed_transactions', 'Failed transactions', ['stage'])
        self.gauge_signer_balances = Gauge(
            'signer_balances',
            f"Signer balances in {follower['denom']}",
            ['address'])
        # Signers whose balance changed (a tx of theirs was included) since the last refresh.
        self.stale_balances = set()

        self.records = new_records()
        if self.config['records']['enable']:
            self.load_records()

    def run(self):
        """
        Start the metrics server (if enabled) and follow new blocks.
        """
        if self.config['prometheus']['enable']:
            self.stale_balances = set(self.signers)
            self.update_balances()
            threading.Thread(target=self.start_metrics_server,
                             daemon=True).start()
        asyncio.run(self.monitor_block())

    def start_metrics_server(self):
        """
        Run prometheus metrics server
        """
        start_http_server(self.config['prometheus']['port'], addr='127.0.0.1')

    def load_records(self):
        """
        Populate records dictionary
        """
        if os.path.exists(self.config['records']['filename']):
            with open(self.config['records']['filename'], 'r', encoding='utf-8') as infile:
                loaded = json.load(infile)
            loaded.pop('tx_hashes', None)  # written by older versions
            self.records = {**new_records(), **loaded}
        else:
            self.save_records()

    def save_records(self):
        """
        Save records dictionary
        """
        with open(self.config['records']['filename'], 'w', encoding='utf-8') as outfile:
            json.dump(self.records, outfile, indent=4)

    def broadcast(self, signer: str, msgs: list, height: int):
        """
        Signs and broadcasts a transaction. Returns the tx hash, or None on failure.
        Transactions rejected by the node (CheckTx) are recorded as failed.
        """
        msg_types = [utils_tx.type_url(msg) for msg in msgs]
        try:
            return self.chain.sign_and_broadcast(
                self.signers[signer], msgs, memo=f'Mimic mainnet block {height}')
        except BroadcastError as err:
            self.record_failure(signer, msg_types, stage='checktx',
                                tx_hash=err.tx_hash, reason=str(err))
            return None
        except (RuntimeError, requests.RequestException) as err:
            # HTTP-level failure (e.g. still rate limited after retries): the tx
            # never reached the node, so it is skipped rather than recorded.
            logging.warning('Leader block %s tx from %s could not be broadcast: %s',
                            height, signer, str(err).splitlines()[-1])
            return None

    def record_success(self, outcome: TxOutcome):
        """
        Update metrics and records for a successfully executed transaction.
        """
        msg_types = outcome.tx.msg_types
        logging.info('Tx %s from %s succeeded at height %s: %s', outcome.tx.tx_hash,
                     outcome.tx.signer, outcome.height, ', '.join(msg_types))
        if self.config['prometheus']['enable']:
            self.counter_transactions.inc()
            for msg_type in msg_types:
                self.counter_messages.labels(msg_type=msg_type).inc()
        if self.config['records']['enable']:
            self.records['total_transactions'] += 1
            self.records['total_messages'] += len(msg_types)
            count_types(self.records['messages'], msg_types)

    def record_failure(self, signer: str, msg_types: list, stage: str,
                       tx_hash: str = '', reason: str = '', height=None):
        """
        Update metrics and records for a failed transaction.
        stage: 'checktx' (rejected at broadcast), 'deliver' (failed on execution)
        or 'timeout' (never included in a block).
        """
        logging.warning('Tx %s from %s failed (%s): %s: %s', tx_hash or '-', signer, stage,
                        ', '.join(msg_types), reason)
        if self.config['prometheus']['enable']:
            self.counter_failed_transactions.labels(stage=stage).inc()
            for msg_type in msg_types:
                self.counter_failed_messages.labels(msg_type=msg_type).inc()
        if self.config['records']['enable']:
            self.records['failed_transactions'] += 1
            self.records['failed_messages_total'] += len(msg_types)
            count_types(self.records['failed_messages'], msg_types)
            self.records['recent_failures'].append({
                'tx_hash': tx_hash, 'signer': signer, 'stage': stage, 'height': height,
                'msg_types': msg_types, 'reason': reason[:500]})
            del self.records['recent_failures'][:-RECENT_FAILURES]

    def record_outcome(self, outcome: TxOutcome):
        """
        Records the final result of a tracked transaction.
        """
        if outcome.included:
            # Fees were charged whether or not execution succeeded.
            self.stale_balances.add(outcome.tx.signer)
        if outcome.success:
            self.record_success(outcome)
            return
        reason = outcome.log
        if outcome.included:
            reason = f'{outcome.codespace} code {outcome.code}: {outcome.log}'
        self.record_failure(outcome.tx.signer, outcome.tx.msg_types,
                            stage='deliver' if outcome.included else 'timeout',
                            tx_hash=outcome.tx.tx_hash, reason=reason, height=outcome.height)

    def mimic_transactions(self, height: int):
        """
        Mimic transactions from the leader chain to the follower chain.
        Each signer signs at most one transaction per block.
        """
        block = utils.get_block_message_types(
            self.config['leader']['rpc'], height)
        if not block:
            logging.info('Leader block %s: empty, nothing to mimic', height)
            return
        self.msg_adapter.begin_block()
        used = set()
        broadcast = 0
        for type_urls in block:
            if len(used) == len(self.signers):
                break
            supported = self.msg_adapter.supported(type_urls)
            if not supported:
                continue
            choice = select_signer(self.signer_queue, used, len(supported),
                                   lambda signer, urls=supported:
                                   self.msg_adapter.build(urls, signer))
            if choice is None:
                continue
            signer, msgs, state = choice
            used.add(signer)
            tx_hash = self.broadcast(signer, msgs, height)
            if tx_hash:
                broadcast += 1
                self.msg_adapter.commit(signer, state)
                msg_types = [utils_tx.type_url(msg) for msg in msgs]
                self.tracker.add(
                    PendingTx(tx_hash, signer, msg_types, self.follower_height))
                logging.info('Leader block %s: broadcast %s from %s: %s', height, tx_hash,
                             signer, ', '.join(msg_types))
        logging.info('Leader block %s: %d txs, %d mimicked',
                     height, len(block), broadcast)

    def update_balances(self):
        """
        Refresh the balance gauge for signers marked stale. A signer whose
        query fails stays stale and is retried on the next block.
        """
        for signer in list(self.stale_balances):
            try:
                self.gauge_signer_balances.labels(
                    address=signer).set(self.chain.balance(signer))
                self.stale_balances.discard(signer)
            except (RuntimeError, requests.RequestException) as err:
                logging.warning('Balance query for %s failed: %s',
                                signer, str(err).splitlines()[-1])

    def resolve_transactions(self, height: int, txs: list, tx_results):
        """
        Records the outcome of pending transactions included in (or timed out by)
        the follower block at height.
        """
        def get_results():
            if tx_results is not None:
                return tx_results
            return utils.get_block_results(self.config['follower']['rpc'], height)
        for outcome in self.tracker.process_block(height, txs, get_results):
            self.record_outcome(outcome)

    def handle_new_block(self, event: tuple):
        """
        Handles a follower NewBlock event: records results of our transactions in
        it, refreshes balances of their signers, then mimics the latest leader block
        if it has not been mimicked yet.
        """
        height, txs, tx_results = event
        self.follower_height = height
        try:
            self.resolve_transactions(height, txs, tx_results)
            if self.config['prometheus']['enable']:
                self.update_balances()
            leader_height = utils.get_current_height(
                self.config['leader']['rpc'])
            if leader_height > self.last_leader_height:
                self.last_leader_height = leader_height
                self.mimic_transactions(leader_height)
        finally:
            if self.config['records']['enable']:
                self.save_records()

    async def monitor_block(self):
        """
        Subscribe to the CometBFT RPC websocket NewBlock event to trigger the mimic routine.
        """
        subscription = json.dumps({
            "jsonrpc": "2.0", "method": "subscribe",
            "params": ["tm.event='NewBlock'"], "id": 1})
        ws_url = websocket_url(self.config['follower']['rpc'])

        async for websocket in websockets.connect(ws_url, max_size=WS_MAX_MESSAGE_BYTES):
            try:
                await websocket.send(subscription)
                logging.info('Subscribed to NewBlock event.')
                while True:
                    event = utils.parse_new_block_event(json.loads(await websocket.recv()))
                    if event is None:
                        continue
                    try:
                        # Run off the event loop so websocket keepalives continue.
                        await asyncio.to_thread(self.handle_new_block, event)
                    except Exception as err:  # pylint: disable=broad-exception-caught
                        logging.error('Block processing failed: %s', err)
            except websockets.exceptions.ConnectionClosed as closed:
                logging.info('Websockets> Connection closed: %s', closed)
