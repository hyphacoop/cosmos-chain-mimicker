"""
Tests for the staking entry cap and handlers.
"""

import pytest

from src.chain_client import StakingState
from src.message_adapter import MessageAdapter

SIGNER = 'cosmos1signer'
GRANTER = 'cosmos1granter'
VALS = ['cosmosvaloper1a', 'cosmosvaloper1b', 'cosmosvaloper1c']
UNDELEGATE = '/cosmos.staking.v1beta1.MsgUndelegate'
REDELEGATE = '/cosmos.staking.v1beta1.MsgBeginRedelegate'


class FakeChain:
    """Chain client stub with configurable staking state."""

    def __init__(self, unbondings=0, redelegations=0, max_entries=7):
        self.states = {
            SIGNER: StakingState(delegations=list(VALS),
                                 pending_entries=unbondings + redelegations),
            GRANTER: StakingState(delegations=[VALS[0]]),
        }
        self._max_entries = max_entries
        self.calls = []

    def bonded_validators(self):
        """All validators are bonded."""
        self.calls.append('validators')
        return list(VALS)

    def max_entries(self):
        """Configured staking max_entries."""
        return self._max_entries

    def staking_state(self, address):
        """Staking state for an address."""
        self.calls.append(('staking', address))
        return self.states.get(address, StakingState())

    def voting_proposals(self):
        """No proposals."""
        return []


def make_adapter(chain, config_extra=None):
    """Builds an adapter for a single signer."""
    config = {'follower': {'denom': 'uatom'},
              'authz': {}, 'ibc': {}, 'wasm': {}}
    config.update(config_extra or {})
    return MessageAdapter(config, chain, [SIGNER], chain.max_entries())


@pytest.mark.parametrize('msg_type', [UNDELEGATE, REDELEGATE])
def test_cap_reached_blocks_staking_msgs(msg_type):
    """4 unbondings + 3 redelegations hit max_entries=7 for both handlers."""
    adapter = make_adapter(FakeChain(unbondings=4, redelegations=3))
    msgs, _ = adapter.build([msg_type], SIGNER)
    assert not msgs


@pytest.mark.parametrize('msg_type', [UNDELEGATE, REDELEGATE])
def test_below_cap_allows_staking_msgs(msg_type):
    """4 unbondings + 2 redelegations leave one slot."""
    adapter = make_adapter(FakeChain(unbondings=4, redelegations=2))
    msgs, state = adapter.build([msg_type], SIGNER)
    assert len(msgs) == 1
    assert state.staking.pending_entries == 7


def test_cap_applies_within_a_tx_and_after_commit():
    """The working state counts entries built in the same tx and committed txs."""
    adapter = make_adapter(FakeChain(unbondings=5))
    msgs, state = adapter.build([UNDELEGATE, REDELEGATE, UNDELEGATE], SIGNER)
    assert len(msgs) == 2
    adapter.commit(SIGNER, state)
    msgs, _ = adapter.build([UNDELEGATE], SIGNER)
    assert not msgs


def test_build_does_not_mutate_cache_without_commit():
    """Discarded builds leave the cached state untouched."""
    adapter = make_adapter(FakeChain(unbondings=6))
    adapter.build([UNDELEGATE], SIGNER)
    assert adapter.staking_state(SIGNER).pending_entries == 6


def test_redelegate_skips_validators_with_incoming_redelegations():
    """Transitive redelegations are avoided."""
    chain = FakeChain()
    chain.states[SIGNER].redelegation_dsts = set(VALS[:2])
    adapter = make_adapter(chain)
    msgs, _ = adapter.build([REDELEGATE], SIGNER)
    assert msgs[0].validator_src_address == VALS[2]


def test_authz_requires_grantee():
    """Signers without an authz grant can't build MsgExec."""
    msg_type = '/cosmos.authz.v1beta1.MsgExec'
    assert not make_adapter(FakeChain()).build([msg_type], SIGNER)[0]
    adapter = make_adapter(FakeChain(), {'authz': {SIGNER: GRANTER}})
    msgs, _ = adapter.build([msg_type], SIGNER)
    assert msgs[0].msgs[0].type_url == \
        '/cosmos.distribution.v1beta1.MsgWithdrawDelegatorReward'


def test_unsupported_types_are_ignored():
    """Liquid staking and unknown types have no handler."""
    adapter = make_adapter(FakeChain())
    assert not adapter.supported(['/gaia.liquid.v1beta1.MsgTokenizeShares'])


def test_non_staking_msgs_make_no_staking_queries():
    """Bank and gov messages never fetch staking state or validators."""
    chain = FakeChain()
    adapter = make_adapter(chain)
    msgs, ctx = adapter.build(['/cosmos.bank.v1beta1.MsgSend',
                               '/cosmos.bank.v1beta1.MsgMultiSend'], SIGNER)
    adapter.commit(SIGNER, ctx)
    assert len(msgs) == 2
    assert not chain.calls


def test_delegate_queries_validators_only():
    """MsgDelegate needs the validator set but not the signer's staking state."""
    chain = FakeChain()
    adapter = make_adapter(chain)
    adapter.build(['/cosmos.staking.v1beta1.MsgDelegate'], SIGNER)
    assert chain.calls == ['validators']


def test_staking_lookups_cached_within_block():
    """Staking state and validators are fetched once per block, then again next block."""
    chain = FakeChain()
    adapter = make_adapter(chain)
    for _ in range(3):
        adapter.build([REDELEGATE], SIGNER)
    assert chain.calls == [('staking', SIGNER), 'validators']
    adapter.begin_block()
    adapter.build([REDELEGATE], SIGNER)
    assert len(chain.calls) == 4
