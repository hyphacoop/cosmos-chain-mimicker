"""
Tests for outcome recording and signer balance refreshes.
"""

import base64
from unittest import mock

from src.chain_mimicker import ChainMimicker
from src.tx_tracker import PendingTx, TxTracker, tx_hash

SEND = '/cosmos.bank.v1beta1.MsgSend'
TRANSFER = '/ibc.applications.transfer.v1.MsgTransfer'


class FakeMetric:
    """Stand-in for prometheus Counter/Gauge."""

    def __init__(self):
        self.values = {}

    def labels(self, **labels):
        """Return a child bound to the label values."""
        key = tuple(labels.values())
        metric = self

        class Child:
            """Labelled child."""

            def set(self, value):
                """Set gauge value."""
                metric.values[key] = value

            def inc(self, amount=1):
                """Increment counter."""
                metric.values[key] = metric.values.get(key, 0) + amount
        return Child()

    def inc(self, amount=1):
        """Increment unlabelled counter."""
        self.values[()] = self.values.get((), 0) + amount


class FakeChain:  # pylint: disable=too-few-public-methods
    """Records balance queries; addresses in `failing` raise."""

    def __init__(self, failing=()):
        self.queried = []
        self.failing = set(failing)

    def balance(self, address):
        """Balance query."""
        self.queried.append(address)
        if address in self.failing:
            raise RuntimeError(
                'Error when sending a GET request.\n Response: 429')
        return 100


def make_mimicker(chain):
    """Builds a mimicker without loading config or connecting."""
    mimicker = ChainMimicker.__new__(ChainMimicker)
    mimicker.config = {'prometheus': {'enable': True, 'port': 8000},
                       'follower': {'rpc': 'http://unused'}}
    mimicker.signers = {'a': None, 'b': None, 'c': None}
    mimicker.chain = chain
    mimicker.tracker = TxTracker()
    mimicker.stale_balances = set()
    for name in ('gauge_signer_balances', 'counter_transactions', 'counter_messages',
                 'counter_failed_transactions', 'counter_failed_messages'):
        setattr(mimicker, name, FakeMetric())
    return mimicker


def track(mimicker, raw: bytes, signer: str, msg_types: list) -> str:
    """Registers a broadcast tx and returns its base64 encoding."""
    tx_b64 = base64.b64encode(raw).decode()
    mimicker.tracker.add(PendingTx(tx_hash(tx_b64), signer, msg_types, 10))
    return tx_b64


def test_only_successful_txs_are_counted():
    """Failed executions go to the failure metrics, not the success counts."""
    # pylint: disable=no-member  # metrics are FakeMetric instances
    mimicker = make_mimicker(FakeChain())
    ok_tx = track(mimicker, b'ok', 'a', [SEND, SEND])
    bad_tx = track(mimicker, b'bad', 'b', [TRANSFER])
    results = [{'code': 0}, {'code': 29,
                             'codespace': 'client', 'log': 'client expired'}]
    mimicker.resolve_transactions(11, [ok_tx, bad_tx], results)

    assert mimicker.counter_transactions.values == {(): 1}
    assert mimicker.counter_messages.values == {(SEND,): 2}
    assert mimicker.counter_failed_transactions.values == {('deliver',): 1}
    assert mimicker.counter_failed_messages.values == {(TRANSFER,): 1}


def test_checktx_failure_recorded():
    """Transactions rejected at broadcast are counted as failed."""
    # pylint: disable=no-member  # metrics are FakeMetric instances
    mimicker = make_mimicker(FakeChain())
    mimicker.record_failure(
        'a', [SEND], stage='checktx', tx_hash='ABC', reason='insufficient')
    assert mimicker.counter_failed_transactions.values == {('checktx',): 1}
    assert not mimicker.counter_transactions.values


def test_metrics_server_default_addr():
    """Metrics bind to localhost unless an address is configured."""
    mimicker = make_mimicker(FakeChain())
    with mock.patch('src.chain_mimicker.start_http_server') as server:
        mimicker.start_metrics_server()
    server.assert_called_once_with(8000, addr='127.0.0.1')


def test_metrics_server_configured_addr():
    """A configured metrics address is passed to the server."""
    mimicker = make_mimicker(FakeChain())
    mimicker.config['prometheus']['addr'] = '0.0.0.0'
    with mock.patch('src.chain_mimicker.start_http_server') as server:
        mimicker.start_metrics_server()
    server.assert_called_once_with(8000, addr='0.0.0.0')


def test_balances_refreshed_for_included_txs_only():
    """Signers are refreshed once after inclusion; timeouts charge no fee."""
    chain = FakeChain()
    mimicker = make_mimicker(chain)
    tx_b64 = track(mimicker, b'ok', 'b', [SEND])
    mimicker.resolve_transactions(11, [tx_b64], [{'code': 1}])
    mimicker.update_balances()
    mimicker.update_balances()
    assert chain.queried == ['b']
    track(mimicker, b'lost', 'c', [SEND])
    mimicker.resolve_transactions(100, [], [])
    mimicker.update_balances()
    assert chain.queried == ['b']


def test_failed_balance_query_is_retried_next_block():
    """A signer whose balance query fails stays stale."""
    chain = FakeChain(failing={'a'})
    mimicker = make_mimicker(chain)
    mimicker.stale_balances.add('a')
    mimicker.update_balances()
    assert mimicker.stale_balances == {'a'}
    chain.failing.clear()
    mimicker.update_balances()
    assert not mimicker.stale_balances
    assert chain.queried == ['a', 'a']
