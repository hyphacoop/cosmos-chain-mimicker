"""
Tests for leader block decoding.
"""

import json
from pathlib import Path

from src import utils

FIXTURE = json.loads(
    (Path(__file__).parent / 'fixtures' / 'leader_block.json').read_text(encoding='utf-8'))


def test_decode_message_types():
    """Type URLs are read from the tx body of a real Cosmos Hub block."""
    types = [utils.decode_message_types(tx) for tx in FIXTURE['txs']]
    assert types == [
        ['/cosmos.bank.v1beta1.MsgSend'],
        ['/gaia.liquid.v1beta1.MsgDisableTokenizeShares',
         '/cosmos.staking.v1beta1.MsgCancelUnbondingDelegation',
         '/gaia.liquid.v1beta1.MsgDisableTokenizeShares',
         '/cosmos.staking.v1beta1.MsgCancelUnbondingDelegation'],
    ]


def test_get_block_message_types_skips_bad_txs(monkeypatch):
    """Undecodable transactions are skipped instead of failing the block."""
    class Response:  # pylint: disable=too-few-public-methods
        """Fake requests response."""

        def raise_for_status(self):
            """No-op."""

        @staticmethod
        def json():
            """Block with one valid and one garbage tx."""
            return {'result': {'block': {'data': {'txs': [FIXTURE['txs'][0], 'AAAA////']}}}}

    monkeypatch.setattr(utils.requests, 'get',
                        lambda *args, **kwargs: Response())
    assert utils.get_block_message_types('http://rpc', 1) == [
        ['/cosmos.bank.v1beta1.MsgSend']]
