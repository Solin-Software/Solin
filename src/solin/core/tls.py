"""System trust for outbound HTTPS on worker threads."""

import ssl
from threading import local
from urllib.request import HTTPSHandler

import aiohttp
import truststore

_worker = local()


def client_context() -> ssl.SSLContext:
    """Reuse a context per worker. Truststore locks a context during a blocking handshake."""
    if not hasattr(_worker, "context"):
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        # Match Python 3.13's create_default_context verification flags.
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
        context.set_alpn_protocols(["http/1.1"])
        _worker.context = context
    return _worker.context


def https_handler() -> HTTPSHandler:
    return HTTPSHandler(context=client_context())


def https_connector() -> aiohttp.TCPConnector:
    """Each session owns a connector bound to its running event loop."""
    return aiohttp.TCPConnector(ssl=client_context())
