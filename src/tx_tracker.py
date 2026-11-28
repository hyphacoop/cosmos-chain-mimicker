"""
Tracks broadcast transactions until their execution result appears in a follower block.
"""

import base64
import hashlib
from dataclasses import dataclass
from typing import Optional


def tx_hash(tx_b64: str) -> str:
    """
    Returns the CometBFT hash (uppercase hex SHA-256) of a base64-encoded transaction.
    """
    return hashlib.sha256(base64.b64decode(tx_b64)).hexdigest().upper()


@dataclass
class PendingTx:
    """
    A transaction accepted into the mempool, awaiting inclusion.
    """
    tx_hash: str
    signer: str
    msg_types: list
    broadcast_height: int  # follower height when broadcast


@dataclass
class TxOutcome:
    """
    Final result of a broadcast transaction.
    included is False when the tx never made it into a block (fees not charged).
    """
    tx: PendingTx
    success: bool
    included: bool
    height: Optional[int] = None
    code: int = 0
    codespace: str = ''
    log: str = ''


class TxTracker:
    """
    Matches pending transactions against the transactions of each new follower block.
    """

    def __init__(self, timeout_blocks: int = 20):
        self.timeout_blocks = timeout_blocks
        self.pending = {}

    def add(self, pending: PendingTx):
        """
        Starts tracking a broadcast transaction.
        """
        pending.tx_hash = pending.tx_hash.upper()
        self.pending[pending.tx_hash] = pending

    def process_block(self, height: int, txs: list, get_results) -> list:
        """
        Resolves pending transactions included in the block at height.

        txs: base64-encoded transactions of the block.
        get_results: callable returning the block's tx results (dicts with code,
        codespace and log), aligned with txs. Only called if a pending tx is included.

        Pending transactions not included within timeout_blocks are resolved as failed.
        """
        outcomes = []
        included = [(index, tx_hash(tx)) for index, tx in enumerate(txs)]
        included = [(index, hsh)
                    for index, hsh in included if hsh in self.pending]
        if included:
            results = get_results()
            for index, hsh in included:
                result = results[index] if index < len(results) else {}
                code = int(result.get('code') or 0)
                outcomes.append(TxOutcome(
                    tx=self.pending.pop(hsh),
                    success=code == 0,
                    included=True,
                    height=height,
                    code=code,
                    codespace=result.get('codespace') or '',
                    log=result.get('log') or ''))
        for hsh, pending in list(self.pending.items()):
            if height - pending.broadcast_height > self.timeout_blocks:
                del self.pending[hsh]
                outcomes.append(TxOutcome(
                    tx=pending, success=False, included=False,
                    log=f'not included within {self.timeout_blocks} blocks'))
        return outcomes
