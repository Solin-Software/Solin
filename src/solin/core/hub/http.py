"""Blocking, authenticated JSON requests to the Hub. Call from a worker."""

import json
import ssl
from contextlib import closing
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from typing import Any
from urllib.parse import urlsplit

from solin.core.tls import client_context

from .hub_access import USER_AGENT, api_key, development_ca
from .settings import HubServer

TIMEOUT_S = 10.0
_MAX_RESPONSE = 1024 * 1024


class HubError(Exception):
    """An operator-facing failure. Use status for decisions and keep the message out of logs."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class HubTransport:
    def __init__(self, server: HubServer, *, timeout: float = TIMEOUT_S) -> None:
        self.server = server
        self.timeout = timeout

    def _connection(self) -> HTTPConnection:
        origin = urlsplit(self.server.public_origin)
        if origin.scheme == "https":
            ca = development_ca()
            context = ssl.create_default_context(cafile=ca) if ca else client_context()
            return HTTPSConnection(origin.netloc, timeout=self.timeout, context=context)
        if origin.scheme == "http" and origin.hostname == "127.0.0.1":
            return HTTPConnection(origin.netloc, timeout=self.timeout)
        raise HubError("The Hub requires HTTPS")

    def post(self, path: str, body: dict[str, Any]) -> Any:
        """Send one request without following redirects. Empty success responses return {}."""
        key = api_key(self.server.domain)
        if not key:
            raise HubError("No Hub key configured")
        headers = {
            "Authorization": f"Bearer {key}",
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
        }
        status = None
        try:
            with closing(self._connection()) as connection:
                connection.request("POST", path, json.dumps(body).encode(), headers)
                with connection.getresponse() as response:
                    status = response.status
                    raw = response.read(_MAX_RESPONSE + 1)
        except (OSError, HTTPException, ValueError) as error:
            raise HubError(f"{self.server.domain} cannot be reached", status=status) from error

        if 300 <= status < 400:
            raise HubError("Unexpected Hub redirect", status=status)
        try:
            if len(raw) > _MAX_RESPONSE:
                raise ValueError
            data = json.loads(raw) if raw else {}
        except (ValueError, RecursionError):
            if status < 300:
                raise HubError("Invalid Hub response", status=status) from None
            data = {}
        if status >= 400:
            detail = str(data.get("error") or "") if isinstance(data, dict) else ""
            message = f"{self.server.domain} answered {status}"
            raise HubError(f"{message}: {detail}" if detail else message, status=status)
        return data
