"""
Tests for signer selection.
"""

from collections import Counter, deque

from src.chain_mimicker import select_signer, websocket_url


def run_blocks(queue, blocks, txs_per_block, build):
    """Simulates blocks and returns how many txs each signer signed."""
    counts = Counter()
    for _ in range(blocks):
        used = set()
        for _ in range(txs_per_block):
            choice = select_signer(queue, used, 1, build)
            if choice:
                used.add(choice[0])
                counts[choice[0]] += 1
    return counts


def test_even_distribution_with_one_tx_per_block():
    """With fewer txs than signers, every signer still gets an equal share."""
    queue = deque(['a', 'b', 'c'])
    counts = run_blocks(queue, 300, 1, lambda signer: (['msg'], None))
    assert counts == {'a': 100, 'b': 100, 'c': 100}


def test_even_distribution_with_two_txs_per_block():
    """Two txs per block over three signers stays even."""
    queue = deque(['a', 'b', 'c'])
    counts = run_blocks(queue, 300, 2, lambda signer: (['msg'], None))
    assert counts == {'a': 200, 'b': 200, 'c': 200}


def test_signer_that_cannot_build_is_skipped():
    """A signer that can't build the tx doesn't consume it."""
    queue = deque(['a', 'b', 'c'])
    choice = select_signer(queue, set(), 1, lambda s: (
        [] if s == 'a' else ['msg'], None))
    assert choice[0] == 'b'
    assert list(queue) == ['a', 'c', 'b']


def test_prefers_signer_that_builds_all_messages():
    """A partial build is only used when no signer can build everything."""
    queue = deque(['a', 'b'])
    builds = {'a': ['m1'], 'b': ['m1', 'm2']}
    assert select_signer(queue, set(), 2, lambda s: (builds[s], None))[
        0] == 'b'


def test_used_signers_are_skipped():
    """Signers that already signed this block are not reused."""
    queue = deque(['a', 'b'])
    assert select_signer(queue, {'a', 'b'}, 1,
                         lambda s: (['msg'], None)) is None


def test_websocket_url():
    """Only the scheme prefix is rewritten."""
    assert websocket_url(
        'https://rpc.example.com/') == 'wss://rpc.example.com/websocket'
    assert websocket_url(
        'http://localhost:26657') == 'ws://localhost:26657/websocket'
