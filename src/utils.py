"""
Helper functions that only require a CometBFT RPC endpoint.
"""

import base64
import logging

import requests
from google.protobuf.message import DecodeError
from cosmpy.protos.cosmos.tx.v1beta1.tx_pb2 import TxBody, TxRaw


def get_current_height(url_rpc: str) -> int:
    """
    Returns the current block height from the RPC endpoint.
    """
    response = requests.get(f"{url_rpc}/status", timeout=5)
    response.raise_for_status()
    return int(response.json()["result"]["sync_info"]["latest_block_height"])


def decode_message_types(tx_b64: str) -> list:
    """
    Returns the message type URLs contained in a base64-encoded transaction.
    """
    raw = TxRaw.FromString(base64.b64decode(tx_b64))
    body = TxBody.FromString(raw.body_bytes)
    return [msg.type_url for msg in body.messages]


def get_block_message_types(url_rpc: str, height: int) -> list:
    """
    Returns a list with one entry per transaction in the block,
    each entry being the list of message type URLs in that transaction.
    """
    response = requests.get(
        f"{url_rpc}/block", params={"height": height}, timeout=10)
    response.raise_for_status()
    txs = response.json()["result"]["block"]["data"]["txs"] or []
    block = []
    for tx in txs:
        try:
            block.append(decode_message_types(tx))
        except DecodeError:
            logging.info('Skipping undecodable tx in leader block %s', height)
    return block
