"""
Converts leader message types into follower messages according to the config parameters.
"""

import copy
import logging
import random

from src import utils_tx
from src.chain_client import StakingState


class TxContext:
    """
    Working state for one candidate transaction. The signer's staking state is
    only fetched when a handler needs it, and is a copy until committed.
    """

    def __init__(self, adapter: 'MessageAdapter', signer: str):
        self._adapter = adapter
        self.signer = signer
        self._staking = None

    @property
    def staking(self) -> StakingState:
        """
        The signer's staking state, fetched on first access.
        """
        if self._staking is None:
            self._staking = copy.deepcopy(
                self._adapter.staking_state(self.signer))
        return self._staking

    @property
    def staking_loaded(self):
        """
        The staking state if a handler already fetched it, else None.
        """
        return self._staking


class MessageAdapter():
    """
    Assembles messages based on their type.

    Chain lookups happen only when a handler needs them and are cached for the
    current block; call begin_block() before processing a new block.
    """

    def __init__(self, config: dict, chain, signer_addresses: list, max_entries: int):
        self.dispatch_table = {
            '/cosmos.bank.v1beta1.MsgSend': self.handle_send,
            '/cosmos.bank.v1beta1.MsgMultiSend': self.handle_multisend,
            '/cosmos.staking.v1beta1.MsgDelegate': self.handle_delegate,
            '/cosmos.staking.v1beta1.MsgBeginRedelegate': self.handle_redelegate,
            '/cosmos.staking.v1beta1.MsgUndelegate': self.handle_undelegate,
            '/cosmos.distribution.v1beta1.MsgWithdrawDelegatorReward': self.handle_withdraw_reward,
            '/cosmos.gov.v1beta1.MsgVote': self.handle_vote,
            '/cosmos.gov.v1.MsgVote': self.handle_vote,
            '/cosmwasm.wasm.v1.MsgExecuteContract': self.handle_wasm_execute,
            '/cosmos.authz.v1beta1.MsgExec': self.handle_authz_exec,
            '/ibc.applications.transfer.v1.MsgTransfer': self.handle_ibc_transfer,
        }
        self.config = config
        self.denom = config['follower']['denom']
        self.chain = chain
        self.signer_addresses = list(signer_addresses)
        self.max_entries = max_entries  # per-account staking entry cap, read at startup
        self._cache = {}
        self._staking = {}

    # Per-block caches

    def begin_block(self):
        """
        Clears cached chain lookups.
        """
        self._cache = {}
        self._staking = {}

    def _cached(self, key, fetch):
        if key not in self._cache:
            self._cache[key] = fetch()
        return self._cache[key]

    def bonded_validators(self) -> list:
        """
        Bonded validator operator addresses (fetched on demand, cached per block).
        """
        return self._cached('validators', self.chain.bonded_validators)

    def voting_proposals(self) -> list:
        """
        Proposal ids in voting period (fetched on demand, cached per block).
        """
        return self._cached('proposals', self.chain.voting_proposals)

    def staking_state(self, address: str) -> StakingState:
        """
        Staking state of an address (fetched on demand, cached per block, updated on commit).
        """
        if address not in self._staking:
            self._staking[address] = self.chain.staking_state(address)
        return self._staking[address]

    # Building

    def supported(self, type_urls: list) -> list:
        """
        Returns the message types that have a handler.
        """
        return [url for url in type_urls if url in self.dispatch_table]

    def build(self, type_urls: list, signer: str):
        """
        Builds the messages for a transaction signed by signer.
        Returns (messages, context); pass the context to commit() if the tx is used.
        """
        ctx = TxContext(self, signer)
        msgs = []
        for url in self.supported(type_urls):
            msg = self.dispatch_table[url](signer, ctx)
            if msg is not None:
                msgs.append(msg)
        return msgs, ctx

    def commit(self, signer: str, ctx: TxContext):
        """
        Records the staking changes made by a broadcast transaction.
        """
        if ctx.staking_loaded is not None:
            self._staking[signer] = ctx.staking_loaded

    # Handlers: each takes the signer address and the tx context, and returns
    # a message or None when it cannot be built for this signer.

    def handle_send(self, signer: str, _ctx: TxContext):
        """
        bank send to another configured signer
        """
        recipients = [
            addr for addr in self.signer_addresses if addr != signer] or [signer]
        return utils_tx.send_msg(signer, random.choice(recipients), 1, self.denom)

    def handle_multisend(self, signer: str, _ctx: TxContext):
        """
        bank multi-send to all configured signers
        """
        return utils_tx.multisend_msg(signer, self.signer_addresses, 1, self.denom)

    def handle_delegate(self, signer: str, ctx: TxContext):
        """
        staking delegate to a random bonded validator
        """
        validators = self.bonded_validators()
        if not validators:
            return None
        val = random.choice(validators)
        # Only track the new delegation if the state was already fetched; no query needed.
        state = ctx.staking_loaded
        if state is not None and val not in state.delegations:
            state.delegations.append(val)
        return utils_tx.delegate_msg(signer, val, 5, self.denom)

    def handle_redelegate(self, signer: str, ctx: TxContext):
        """
        staking redelegate from an existing delegation, subject to the max_entries cap
        """
        state = ctx.staking
        if state.pending_entries >= self.max_entries:
            return None
        # A validator that received a redelegation can't be redelegated from until it matures.
        sources = [
            val for val in state.delegations if val not in state.redelegation_dsts]
        if not sources:
            return None
        src = random.choice(sources)
        destinations = [val for val in self.bonded_validators() if val != src]
        if not destinations:
            return None
        dst = random.choice(destinations)
        state.pending_entries += 1
        state.redelegation_dsts.add(dst)
        if dst not in state.delegations:
            state.delegations.append(dst)
        return utils_tx.redelegate_msg(signer, src, dst, 1, self.denom)

    def handle_undelegate(self, signer: str, ctx: TxContext):
        """
        staking unbond from an existing delegation, subject to the max_entries cap
        """
        state = ctx.staking
        if state.pending_entries >= self.max_entries or not state.delegations:
            return None
        val = random.choice(state.delegations)
        state.pending_entries += 1
        return utils_tx.undelegate_msg(signer, val, 1, self.denom)

    def handle_withdraw_reward(self, signer: str, ctx: TxContext):
        """
        distribution withdraw-rewards from an existing delegation
        """
        delegations = ctx.staking.delegations
        if not delegations:
            return None
        return utils_tx.withdraw_reward_msg(signer, random.choice(delegations))

    def handle_vote(self, signer: str, _ctx: TxContext):
        """
        gov vote yes on a proposal in voting period
        """
        proposals = self.voting_proposals()
        if not proposals:
            logging.info('MsgVote skipped: no proposals in voting period.')
            return None
        return utils_tx.vote_msg(signer, random.choice(proposals))

    def handle_wasm_execute(self, signer: str, _ctx: TxContext):
        """
        wasm execute of the configured contract command
        """
        wasm = self.config.get('wasm', {})
        if not wasm.get('contract') or not wasm.get('command'):
            return None
        return utils_tx.wasm_execute_msg(signer, wasm['contract'], wasm['command'])

    def handle_authz_exec(self, signer: str, _ctx: TxContext):
        """
        authz exec of withdraw-rewards on behalf of the signer's configured granter
        """
        granter = self.config.get('authz', {}).get(signer)
        if not granter:
            return None
        delegations = self.staking_state(granter).delegations
        if not delegations:
            return None
        vals = random.sample(delegations, random.randint(
            1, min(5, len(delegations))))
        return utils_tx.authz_exec_msg(
            signer, [utils_tx.withdraw_reward_msg(granter, val) for val in vals])

    def handle_ibc_transfer(self, signer: str, _ctx: TxContext):
        """
        ibc-transfer transfer to the configured recipient
        """
        ibc = self.config.get('ibc', {})
        if not ibc.get('recipient') or not ibc.get('channel'):
            return None
        return utils_tx.ibc_transfer_msg(
            signer, ibc['recipient'], ibc['channel'], 1, self.denom)
