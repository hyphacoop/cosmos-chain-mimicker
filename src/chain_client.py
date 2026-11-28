"""
Queries and transaction submission for the follower chain, using cosmpy
against the chain's REST (LCD) API.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from cosmpy.aerial.client import LedgerClient, NetworkConfig
from cosmpy.aerial.exceptions import BroadcastError
from cosmpy.aerial.tx import SigningCfg, Transaction, TxFee
from cosmpy.protos.cosmos.base.query.v1beta1.pagination_pb2 import PageRequest
from cosmpy.protos.cosmos.staking.v1beta1 import query_pb2 as staking_query

SEQUENCE_ERRORS = ('account sequence mismatch', 'incorrect account sequence')


class RateLimitRetry(Retry):
    """
    Retries rate limits (429) on any request, honoring Retry-After.
    Gateway errors (5xx) are only retried for GETs: a broadcast that hit a 5xx
    may already have reached the node, and resending it would be a duplicate.
    """

    def is_retry(self, method: str, status_code: int, has_retry_after: bool = False) -> bool:
        if method.upper() == 'POST' and status_code != 429:
            return False
        return super().is_retry(method, status_code, has_retry_after)


def retrying_adapter() -> HTTPAdapter:
    """
    HTTP adapter with exponential backoff (1s, 2s, 4s, ... capped at 30s).
    After the last attempt the error response is returned to the caller.
    """
    return HTTPAdapter(max_retries=RateLimitRetry(
        total=5,
        backoff_factor=1,
        backoff_max=30,
        status_forcelist=(429, 502, 503, 504),
        allowed_methods=frozenset({'GET', 'POST'}),
        raise_on_status=False,
    ))


def mount_retries(session: requests.Session):
    """
    Applies the retrying adapter to all http(s) requests made by a session.
    """
    adapter = retrying_adapter()
    session.mount('https://', adapter)
    session.mount('http://', adapter)


@dataclass
class StakingState:
    """
    Snapshot of a delegator's staking positions.
    """
    delegations: list = field(
        default_factory=list)  # validator operator addresses
    pending_entries: int = 0  # unbonding + redelegation entries not yet matured
    # validators with incoming redelegations
    redelegation_dsts: set = field(default_factory=set)


def _is_pending(completion_time, now: datetime) -> bool:
    """
    True when a staking entry's completion time is still in the future.
    """
    return completion_time.ToDatetime(tzinfo=timezone.utc) > now


def _paginate(query, request):
    """
    Runs a paginated cosmpy query, yielding each page's response.
    """
    next_key = b''
    while True:
        request.pagination.CopyFrom(PageRequest(key=next_key, limit=500))
        response = query(request)
        yield response
        next_key = response.pagination.next_key
        if not next_key:
            break


class ChainClient:
    """
    Thin wrapper around cosmpy's LedgerClient exposing the queries the mimicker needs.
    """

    def __init__(self, follower_config: dict):
        self.denom = follower_config['denom']
        self.chain_id = follower_config['chain_id']
        self.gas_price = float(follower_config.get('gas_price', 0.005))
        self.gas_limit = int(follower_config.get('gas_limit', 1000000))
        self.rest_url = follower_config['api'].removeprefix(
            'rest+').rstrip('/')
        self.client = LedgerClient(NetworkConfig(
            chain_id=self.chain_id,
            url=f'rest+{self.rest_url}',
            fee_minimum_gas_price=self.gas_price,
            fee_denomination=self.denom,
            staking_denomination=self.denom,
        ))
        # All of LedgerClient's REST module clients share this RestClient session.
        mount_retries(
            self.client.txs.rest_client._session)  # pylint: disable=protected-access
        self.session = requests.Session()
        mount_retries(self.session)
        self._accounts = {}  # address -> [account_number, sequence]

    # Queries

    def balance(self, address: str) -> int:
        """
        Returns the address balance in the configured denom.
        """
        return self.client.query_bank_balance(address, self.denom)

    def bonded_validators(self) -> list:
        """
        Returns the operator addresses of all bonded validators.
        """
        validators = []
        request = staking_query.QueryValidatorsRequest(
            status='BOND_STATUS_BONDED')
        for page in _paginate(self.client.staking.Validators, request):
            validators.extend(val.operator_address for val in page.validators)
        return validators

    def max_entries(self) -> int:
        """
        Returns the staking module's max_entries param.
        """
        return int(self.client.staking.Params(
            staking_query.QueryParamsRequest()).params.max_entries)

    def staking_state(self, address: str) -> StakingState:
        """
        Returns the delegations and pending unbonding/redelegation entries of a delegator.
        """
        state = StakingState()
        now = datetime.now(timezone.utc)

        request = staking_query.QueryDelegatorDelegationsRequest(
            delegator_addr=address)
        for page in _paginate(self.client.staking.DelegatorDelegations, request):
            state.delegations.extend(
                resp.delegation.validator_address for resp in page.delegation_responses
                if int(resp.balance.amount or 0) > 0)

        request = staking_query.QueryDelegatorUnbondingDelegationsRequest(
            delegator_addr=address)
        for page in _paginate(self.client.staking.DelegatorUnbondingDelegations, request):
            for unbonding in page.unbonding_responses:
                state.pending_entries += sum(
                    1 for entry in unbonding.entries if _is_pending(entry.completion_time, now))

        request = staking_query.QueryRedelegationsRequest(
            delegator_addr=address)
        for page in _paginate(self.client.staking.Redelegations, request):
            for redel in page.redelegation_responses:
                pending = sum(
                    1 for entry in redel.entries
                    if _is_pending(entry.redelegation_entry.completion_time, now))
                if pending:
                    state.pending_entries += pending
                    state.redelegation_dsts.add(
                        redel.redelegation.validator_dst_address)
        return state

    def voting_proposals(self) -> list:
        """
        Returns the ids of gov proposals currently in their voting period.
        """
        response = self.session.get(
            f'{self.rest_url}/cosmos/gov/v1/proposals',
            params={'proposal_status': 'PROPOSAL_STATUS_VOTING_PERIOD'},
            timeout=10)
        response.raise_for_status()
        return [int(prop['id']) for prop in response.json().get('proposals', [])]

    # Transactions

    def _account(self, address: str, refresh: bool = False):
        if refresh or address not in self._accounts:
            account = self.client.query_account(address)
            self._accounts[address] = [account.number, account.sequence]
        return self._accounts[address]

    def _signed_tx(self, signer, msgs: list, memo: str) -> Transaction:
        account_number, sequence = self._account(signer.address)
        tx = Transaction()
        for msg in msgs:
            tx.add_message(msg)
        fee = TxFee(
            amount=f'{int(self.gas_limit * self.gas_price)}{self.denom}',
            gas_limit=self.gas_limit)
        tx.seal(SigningCfg.direct(signer.wallet.public_key(),
                sequence), fee=fee, memo=memo)
        tx.sign(signer.wallet.signer(), self.chain_id, account_number)
        return tx.complete()

    def sign_and_broadcast(self, signer, msgs: list, memo: str = '') -> str:
        """
        Signs and broadcasts (sync mode) a transaction, returning its hash.
        Retries once with a refreshed sequence on a sequence mismatch.
        Raises BroadcastError if the transaction fails CheckTx.
        """
        try:
            submitted = self.client.broadcast_tx(
                self._signed_tx(signer, msgs, memo))
        except BroadcastError as err:
            if not any(text in str(err) for text in SEQUENCE_ERRORS):
                raise
            logging.info('Sequence mismatch for %s, resyncing', signer.address)
            self._account(signer.address, refresh=True)
            submitted = self.client.broadcast_tx(
                self._signed_tx(signer, msgs, memo))
        self._accounts[signer.address][1] += 1
        return submitted.tx_hash
