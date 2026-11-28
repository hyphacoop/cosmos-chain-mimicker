"""
Tests for HTTP retry behaviour of the chain client.
"""

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests

from src.chain_client import ChainClient, RateLimitRetry, mount_retries, retrying_adapter


def test_retry_policy():
    """429 is retried for any method; 5xx only for GETs."""
    retry = retrying_adapter().max_retries
    assert retry.is_retry('POST', 429)
    assert retry.is_retry('GET', 429)
    assert retry.is_retry('GET', 503)
    assert not retry.is_retry('POST', 503)
    assert not retry.is_retry('GET', 400)


def serve(statuses):
    """Starts a local server answering with the given statuses in order."""
    calls = []

    class Handler(BaseHTTPRequestHandler):
        """Replies with the next queued status."""

        def do_POST(self):  # pylint: disable=invalid-name
            """Handle POST."""
            self.rfile.read(int(self.headers.get('Content-Length', 0)))
            status = statuses[min(len(calls), len(statuses) - 1)]
            calls.append(status)
            self.send_response(status)
            self.send_header('Retry-After', '0')
            self.send_header('Content-Length', '2')
            self.end_headers()
            self.wfile.write(b'{}')

        def log_message(self, *args):  # pylint: disable=arguments-differ
            """Silence request logs."""

    server = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, calls


def test_post_retried_after_rate_limit():
    """A rate-limited broadcast is resent until it succeeds."""
    server, calls = serve([429, 429, 200])
    session = requests.Session()
    mount_retries(session)
    try:
        response = session.post(
            f'http://127.0.0.1:{server.server_port}/txs', json={}, timeout=5)
    finally:
        server.shutdown()
    assert response.status_code == 200
    assert calls == [429, 429, 200]


def test_post_not_retried_after_gateway_error():
    """A broadcast that hit a 5xx is not resent (it may have reached the node)."""
    server, calls = serve([502, 200])
    session = requests.Session()
    mount_retries(session)
    try:
        response = session.post(
            f'http://127.0.0.1:{server.server_port}/txs', json={}, timeout=5)
    finally:
        server.shutdown()
    assert response.status_code == 502
    assert calls == [502]


def test_chain_client_mounts_retries_on_shared_session():
    """Every cosmpy REST module client uses the retrying session."""
    chain = ChainClient(
        {'denom': 'uatom', 'chain_id': 'test', 'api': 'https://lcd.example'})
    # pylint: disable=protected-access
    for session in (chain.client.staking._rest_api._session,
                    chain.client.bank._rest_api._session,
                    chain.client.txs.rest_client._session,
                    chain.session):
        assert isinstance(session.get_adapter(
            'https://lcd.example').max_retries, RateLimitRetry)
