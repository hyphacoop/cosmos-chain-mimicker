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


def parse_new_block_event(message: dict):
    """
    Extracts (height, txs, tx_results) from a NewBlock websocket event.
    tx_results is None when the node doesn't include them (CometBFT < 0.38).
    Returns None for other messages, such as the subscription acknowledgement.
    """
    data = message.get('result', {}).get('data', {})
    if data.get('type') != 'tendermint/event/NewBlock':
        return None
    value = data['value']
    block = value['block']
    txs = block['data']['txs'] or []
    finalize = value.get('result_finalize_block')
    tx_results = (finalize.get('tx_results') or []
                  ) if finalize is not None else None
    return int(block['header']['height']), txs, tx_results


def get_block_results(url_rpc: str, height: int) -> list:
    """
    Returns the execution results of the transactions in a block.
    """
    response = requests.get(
        f"{url_rpc}/block_results", params={"height": height}, timeout=10)
    response.raise_for_status()
    return response.json()["result"].get("txs_results") or []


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
