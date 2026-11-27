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

import toml
import websockets
from cosmpy.aerial.exceptions import BroadcastError
from prometheus_client import start_http_server, Counter, Gauge

from src import utils, utils_tx
from src.chain_client import ChainClient
from src.message_adapter import MessageAdapter
from src.signers import load_signers

REQUIRED_FOLLOWER_KEYS = ('rpc', 'api', 'chain_id',
                          'prefix', 'denom', 'signers')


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
        self.msg_adapter = MessageAdapter(
            self.config, self.chain, list(self.signers))
        self.last_leader_height = 0

        self.counter_messages = Counter(
            'messages', 'Total processed messages', ['msg_type'])
        self.counter_transactions = Counter(
            'transactions', 'Total processed transactions')
        self.counter_gas = Counter('gas_total', 'Total consumed gas')
        self.gauge_signer_balances = Gauge(
            'signer_balances',
            f"Signer balances in {follower['denom']}",
            ['address'])

        self.records = {
            'total_messages': 0,
            'total_transactions': 0,
            'messages': {},
            'tx_hashes': []
        }
        if self.config['records']['enable']:
            self.load_records()

    def run(self):
        """
        Start the metrics server (if enabled) and follow new blocks.
        """
        if self.config['prometheus']['enable']:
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
                self.records = json.load(infile)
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
        """
        try:
            return self.chain.sign_and_broadcast(
                self.signers[signer], msgs, memo=f'Mimic mainnet block {height}')
        except BroadcastError as err:
            logging.info('Leader block %s tx from %s failed: %s: %s',
                         height, signer, utils_tx.type_url(msgs[0]), err)
            return None

    def record_tx(self, tx_hash: str, msgs: list):
        """
        Update metrics and records for a broadcast transaction.
        """
        self.records['tx_hashes'].append(tx_hash)
        if self.config['prometheus']['enable']:
            self.counter_transactions.inc()
        if self.config['records']['enable']:
            self.records['total_transactions'] += 1
            self.records['total_messages'] += len(msgs)
        for msg in msgs:
            msg_type = utils_tx.type_url(msg)
            if self.config['prometheus']['enable']:
                self.counter_messages.labels(msg_type=msg_type).inc()
            if self.config['records']['enable']:
                self.records['messages'][msg_type] = self.records['messages'].get(
                    msg_type, 0) + 1

    def mimic_transactions(self, height: int):
        """
        Mimic transactions from the leader chain to the follower chain.
        Each signer signs at most one transaction per block.
        """
        block = utils.get_block_message_types(
            self.config['leader']['rpc'], height)
        if not block:
            logging.info("No transactions to mimic.")
            return
        self.msg_adapter.begin_block()
        used = set()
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
                self.msg_adapter.commit(signer, state)
                self.record_tx(tx_hash, msgs)

    def calculate_gas(self):
        """
        Update gas metrics for available tx hashes
        """
        gas_amount = 0
        for tx_hash in self.records['tx_hashes']:
            gas_used = self.chain.tx_gas_used(tx_hash)
            if gas_used:
                gas_amount += gas_used
        self.records['tx_hashes'].clear()
        self.counter_gas.inc(gas_amount)

    def update_balances(self):
        """
        Update balance metrics for available signers
        """
        for signer in self.signers:
            self.gauge_signer_balances.labels(
                address=signer).set(self.chain.balance(signer))

    def process_block(self):
        """
        Mimic the latest leader block if it has not been mimicked yet.
        """
        leader_height = utils.get_current_height(self.config['leader']['rpc'])
        if leader_height <= self.last_leader_height:
            return
        self.last_leader_height = leader_height
        if self.config['prometheus']['enable']:
            self.calculate_gas()
            self.update_balances()
        self.mimic_transactions(leader_height)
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

        async for websocket in websockets.connect(ws_url):
            try:
                await websocket.send(subscription)
                logging.info('Subscribed to NewBlock event.')
                while True:
                    await websocket.recv()
                    try:
                        # Run off the event loop so websocket keepalives continue.
                        await asyncio.to_thread(self.process_block)
                    except Exception as err:  # pylint: disable=broad-exception-caught
                        logging.error('Block processing failed: %s', err)
            except websockets.exceptions.ConnectionClosed as closed:
                logging.info('Websockets> Connection closed: %s', closed)
