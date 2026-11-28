"""
Helper functions that assemble protobuf transaction messages.
"""

import json
import time

from google.protobuf.any_pb2 import Any as ProtoAny
from cosmpy.protos.cosmos.authz.v1beta1.tx_pb2 import MsgExec
from cosmpy.protos.cosmos.bank.v1beta1.bank_pb2 import Input, Output
from cosmpy.protos.cosmos.bank.v1beta1.tx_pb2 import MsgMultiSend, MsgSend
from cosmpy.protos.cosmos.base.v1beta1.coin_pb2 import Coin
from cosmpy.protos.cosmos.distribution.v1beta1.tx_pb2 import MsgWithdrawDelegatorReward
from cosmpy.protos.cosmos.gov.v1 import gov_pb2
from cosmpy.protos.cosmos.gov.v1.tx_pb2 import MsgVote
from cosmpy.protos.cosmos.staking.v1beta1.tx_pb2 import (
    MsgBeginRedelegate, MsgDelegate, MsgUndelegate)
from cosmpy.protos.cosmwasm.wasm.v1.tx_pb2 import MsgExecuteContract
from cosmpy.protos.ibc.applications.transfer.v1.tx_pb2 import MsgTransfer
from cosmpy.protos.ibc.core.client.v1.client_pb2 import Height


def type_url(msg) -> str:
    """
    Returns the type URL of a protobuf message.
    """
    return f'/{msg.DESCRIPTOR.full_name}'


def coin(amount: int, denom: str) -> Coin:
    """
    Assemble a coin
    """
    return Coin(denom=denom, amount=str(amount))


def send_msg(sender: str, recipient: str, amount: int, denom: str) -> MsgSend:
    """
    Assemble bank send message
    """
    return MsgSend(from_address=sender, to_address=recipient, amount=[coin(amount, denom)])


def multisend_msg(sender: str, recipients: list, amount: int, denom: str) -> MsgMultiSend:
    """
    Assemble bank multi-send message
    """
    return MsgMultiSend(
        inputs=[Input(address=sender, coins=[
                      coin(amount * len(recipients), denom)])],
        outputs=[Output(address=recipient, coins=[coin(amount, denom)])
                 for recipient in recipients])


def delegate_msg(del_addr: str, val_addr: str, amount: int, denom: str) -> MsgDelegate:
    """
    Assemble staking delegate message
    """
    return MsgDelegate(
        delegator_address=del_addr, validator_address=val_addr, amount=coin(amount, denom))


def redelegate_msg(del_addr: str, src_addr: str, dst_addr: str,
                   amount: int, denom: str) -> MsgBeginRedelegate:
    """
    Assemble staking redelegate message
    """
    return MsgBeginRedelegate(
        delegator_address=del_addr,
        validator_src_address=src_addr,
        validator_dst_address=dst_addr,
        amount=coin(amount, denom))


def undelegate_msg(del_addr: str, val_addr: str, amount: int, denom: str) -> MsgUndelegate:
    """
    Assemble staking unbond message
    """
    return MsgUndelegate(
        delegator_address=del_addr, validator_address=val_addr, amount=coin(amount, denom))


def withdraw_reward_msg(del_addr: str, val_addr: str) -> MsgWithdrawDelegatorReward:
    """
    Assemble distribution withdraw-reward message
    """
    return MsgWithdrawDelegatorReward(delegator_address=del_addr, validator_address=val_addr)


def vote_msg(voter: str, proposal_id: int, option: int = gov_pb2.VOTE_OPTION_YES) -> MsgVote:
    """
    Assemble gov v1 vote message
    """
    return MsgVote(proposal_id=proposal_id, voter=voter, option=option)


def authz_exec_msg(grantee: str, msgs: list) -> MsgExec:
    """
    Assemble authz exec message wrapping the provided messages
    """
    packed = []
    for msg in msgs:
        proto_any = ProtoAny()
        proto_any.Pack(msg, type_url_prefix='/')
        packed.append(proto_any)
    return MsgExec(grantee=grantee, msgs=packed)


def ibc_transfer_msg(sender: str, receiver: str, channel: str, amount: int, denom: str,
                     timeout_offset_ns: int = 3600 * 10**9) -> MsgTransfer:
    """
    Assemble ibc-transfer transfer message with a timestamp timeout
    """
    return MsgTransfer(
        source_port='transfer',
        source_channel=channel,
        token=coin(amount, denom),
        sender=sender,
        receiver=receiver,
        timeout_height=Height(revision_number=0, revision_height=0),
        timeout_timestamp=time.time_ns() + timeout_offset_ns)


def wasm_execute_msg(sender: str, contract: str, msg: str, funds: list = None) \
        -> MsgExecuteContract:
    """
    Assemble wasm execute message from a JSON string
    """
    json.loads(msg)  # fail early on invalid JSON
    return MsgExecuteContract(
        sender=sender, contract=contract, msg=msg.encode('utf-8'), funds=funds or [])
