"""
HTTP server for the /health endpoint and Prometheus metrics.
"""
import json
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from prometheus_client import make_wsgi_app

HEALTH_PATH = '/health'


def _respond(start_response, status: str, body: bytes, content_type: str):
    start_response(status, [('Content-Type', content_type),
                            ('Content-Length', str(len(body)))])
    return [body]


def make_app(health_fn=None, metrics_enabled: bool = True):
    """
    Builds the WSGI app.
    health_fn: callable() -> (healthy, details), or None to disable /health.
    metrics_enabled: serve Prometheus metrics on every other path.
    """
    metrics_app = make_wsgi_app() if metrics_enabled else None

    def app(environ, start_response):
        if environ.get('PATH_INFO') == HEALTH_PATH and health_fn is not None:
            healthy, details = health_fn()
            body = json.dumps(
                {'status': 'ok' if healthy else 'stale', **details}).encode()
            status = '200 OK' if healthy else '503 Service Unavailable'
            return _respond(start_response, status, body, 'application/json')
        if metrics_app is not None:
            return metrics_app(environ, start_response)
        return _respond(start_response, '404 Not Found', b'Not Found\n', 'text/plain')
    return app


class _ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    """Handles each request in its own daemon thread."""
    daemon_threads = True


class _SilentHandler(WSGIRequestHandler):
    """Does not log requests (probes would flood stdout)."""

    def log_message(self, format, *args):  # pylint: disable=redefined-builtin
        pass


def serve(app, addr: str, port: int):
    """
    Serves app forever (blocking).
    """
    httpd = make_server(addr, port, app, _ThreadingWSGIServer,
                        handler_class=_SilentHandler)
    httpd.serve_forever()
