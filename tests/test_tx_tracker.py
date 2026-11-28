"""
Tests for transaction outcome tracking.
"""

import base64
import hashlib

from src import utils
from src.tx_tracker import PendingTx, TxTracker, tx_hash

TX_A = base64.b64encode(b'tx-a').decode()
TX_B = base64.b64encode(b'tx-b').decode()
OTHER = base64.b64encode(b'someone else').decode()


def pending(tx_b64, height=10, signer='cosmos1a'):
    """Pending tx for a base64 tx, with a lowercase hash as an API might return."""
    return PendingTx(tx_hash(tx_b64).lower(), signer, ['/cosmos.bank.v1beta1.MsgSend'], height)


def test_tx_hash_matches_cometbft():
    """CometBFT hashes are uppercase hex SHA-256 of the raw tx bytes."""
    assert tx_hash(TX_A) == hashlib.sha256(b'tx-a').hexdigest().upper()


def test_included_txs_resolved_with_their_result():
    """Success and failure are read from the result aligned with each tx."""
    tracker = TxTracker()
    tracker.add(pending(TX_A))
    tracker.add(pending(TX_B))
    results = [{}, {'code': 0}, {'code': 29,
                                 'codespace': 'client', 'log': 'expired'}]
    outcomes = tracker.process_block(11, [OTHER, TX_A, TX_B], lambda: results)
    by_tx = {o.tx.tx_hash: o for o in outcomes}
    assert by_tx[tx_hash(TX_A)].success and by_tx[tx_hash(TX_A)].included
    failed = by_tx[tx_hash(TX_B)]
    assert (failed.success, failed.included, failed.code, failed.codespace, failed.height) == \
        (False, True, 29, 'client', 11)
    assert not tracker.pending


def test_results_only_fetched_when_needed():
    """Blocks without our transactions don't fetch results."""
    tracker = TxTracker()
    tracker.add(pending(TX_A))

    def fail():
        raise AssertionError('results fetched')
    assert not tracker.process_block(11, [OTHER], fail)
    assert len(tracker.pending) == 1


def test_timeout():
    """Txs not included within the timeout fail as not included."""
    tracker = TxTracker(timeout_blocks=2)
    tracker.add(pending(TX_A, height=10))
    assert not tracker.process_block(12, [], list)
    outcomes = tracker.process_block(13, [], list)
    assert len(outcomes) == 1
    assert not outcomes[0].success and not outcomes[0].included


def test_parse_new_block_event():
    """NewBlock events yield height, txs and finalize-block results."""
    event = {'result': {'data': {'type': 'tendermint/event/NewBlock', 'value': {
        'block': {'header': {'height': '42'}, 'data': {'txs': [TX_A]}},
        'result_finalize_block': {'tx_results': [{'code': 0}]}}}}}
    assert utils.parse_new_block_event(event) == (42, [TX_A], [{'code': 0}])
    del event['result']['data']['value']['result_finalize_block']
    assert utils.parse_new_block_event(event) == (42, [TX_A], None)
    assert utils.parse_new_block_event(
        {'jsonrpc': '2.0', 'id': 1, 'result': {}}) is None
