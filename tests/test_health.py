"""
Tests for the /health endpoint and the HTTP server setup.
"""

import json
from unittest import mock
from wsgiref.util import setup_testing_defaults

from src import http_server
from src.chain_mimicker import ChainMimicker, load_config
from src.tx_tracker import TxTracker

CONFIG = """
[leader]
rpc = "http://leader"
[follower]
rpc = "http://follower"
api = "http://api"
chain_id = "test"
prefix = "cosmos"
denom = "uatom"
signers = ["keys/signer1.mnemonic"]
"""


def make_mimicker(now=0.0):
    """Builds a mimicker without loading config or connecting."""
    mimicker = ChainMimicker.__new__(ChainMimicker)
    mimicker.config = {'prometheus': {'enable': False, 'port': 8000, 'addr': '127.0.0.1'},
                       'health': {'enable': True, 'max_block_age': 120},
                       'follower': {'rpc': 'http://unused'},
                       'leader': {'rpc': 'http://unused'}}
    mimicker.tracker = TxTracker()
    mimicker.follower_height = 0
    mimicker.last_leader_height = 0
    mimicker.last_block_time = now
    return mimicker


def call(app, path):
    """Calls a WSGI app; returns (status, body)."""
    environ = {'PATH_INFO': path}
    setup_testing_defaults(environ)
    result = {}

    def start_response(status, _headers):
        result['status'] = status
    body = b''.join(app(environ, start_response))
    return result['status'], body


def test_health_tracks_block_age():
    """Healthy within max_block_age of startup or the last block, stale after."""
    mimicker = make_mimicker(now=1000.0)
    with mock.patch('src.chain_mimicker.time.monotonic') as monotonic:
        monotonic.return_value = 1100.0
        assert mimicker.health()[0]
        monotonic.return_value = 1121.0
        healthy, details = mimicker.health()
        assert not healthy
        assert details['seconds_since_block'] == 121.0

        with mock.patch('src.chain_mimicker.utils.get_current_height', return_value=0):
            mimicker.handle_new_block((7, [], []))
        monotonic.return_value = 1200.0
        healthy, details = mimicker.health()
        assert healthy
        assert details['follower_height'] == 7
        monotonic.return_value = 1242.0
        assert not mimicker.health()[0]


def test_block_counts_even_if_processing_fails():
    """A block that fails to process still refreshes the health timestamp."""
    mimicker = make_mimicker(now=0.0)
    with mock.patch('src.chain_mimicker.time.monotonic', return_value=500.0), \
            mock.patch('src.chain_mimicker.utils.get_current_height',
                       side_effect=RuntimeError('leader down')):
        try:
            mimicker.handle_new_block((3, [], []))
        except RuntimeError:
            pass
    assert mimicker.last_block_time == 500.0


def test_health_endpoint_status_codes():
    """/health returns 200 or 503 with a JSON body."""
    state = {'healthy': True}
    app = http_server.make_app(
        lambda: (state['healthy'], {'follower_height': 5}), metrics_enabled=False)
    status, body = call(app, '/health')
    assert status == '200 OK'
    assert json.loads(body) == {'status': 'ok', 'follower_height': 5}
    state['healthy'] = False
    status, body = call(app, '/health')
    assert status == '503 Service Unavailable'
    assert json.loads(body)['status'] == 'stale'


def test_metrics_delegated_when_enabled():
    """Other paths serve Prometheus metrics, or 404 when metrics are off."""
    enabled = http_server.make_app(lambda: (True, {}), metrics_enabled=True)
    status, body = call(enabled, '/metrics')
    assert status.startswith('200')
    assert b'# HELP' in body
    disabled = http_server.make_app(lambda: (True, {}), metrics_enabled=False)
    assert call(disabled, '/metrics')[0] == '404 Not Found'


def test_health_disabled_returns_404():
    """Without a health function, /health is not served."""
    app = http_server.make_app(None, metrics_enabled=False)
    assert call(app, '/health')[0] == '404 Not Found'


def test_load_config_defaults(tmp_path):
    """Health and HTTP server defaults are applied."""
    path = tmp_path / 'config.toml'
    path.write_text(CONFIG)
    config = load_config(str(path))
    assert config['health'] == {'enable': True, 'max_block_age': 120}
    assert config['prometheus'] == {
        'enable': False, 'port': 8000, 'addr': '127.0.0.1'}


def test_http_server_uses_configured_addr():
    """The server binds the configured address and port."""
    mimicker = make_mimicker()
    mimicker.config['prometheus']['addr'] = '0.0.0.0'
    with mock.patch('src.chain_mimicker.http_server.serve') as serve:
        mimicker.start_http_server()
    _, addr, port = serve.call_args.args
    assert (addr, port) == ('0.0.0.0', 8000)


def test_run_starts_server_for_health_only():
    """The HTTP server starts when health is enabled even if metrics are off."""
    mimicker = make_mimicker()
    with mock.patch('src.chain_mimicker.threading.Thread') as thread, \
            mock.patch('src.chain_mimicker.asyncio.run') as run, \
            mock.patch.object(ChainMimicker, 'monitor_block', mock.Mock()):
        mimicker.run()
    thread.assert_called_once()
    run.assert_called_once()
    mimicker.config['health']['enable'] = False
    with mock.patch('src.chain_mimicker.threading.Thread') as thread, \
            mock.patch('src.chain_mimicker.asyncio.run'), \
            mock.patch.object(ChainMimicker, 'monitor_block', mock.Mock()):
        mimicker.run()
    thread.assert_not_called()
