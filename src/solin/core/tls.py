"""Shared TLS client verification for blocking requests on worker threads."""

import ssl
from functools import cache
from threading import Lock
from urllib.request import HTTPSHandler

_LOCK = Lock()


@cache
def _context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.set_alpn_protocols(["http/1.1"])
    return context


def https_handler() -> HTTPSHandler:
    """Load the system certificates once per process.

    urllib otherwise reloads them for every request, holding the GIL and stalling the GUI thread.
    """
    with _LOCK:
        return HTTPSHandler(context=_context())
