"""A sending device that speaks the receive protocol over a real loopback connection."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPResponse
from ipaddress import IPv4Address
from unittest.mock import patch
from urllib.parse import urlsplit

from PySide6.QtCore import QBuffer
from PySide6.QtGui import QImage, QImageWriter

from solin.core import lan
from solin.core.lan import LanInterface


class Device:
    def __init__(self, url: str):
        parts = urlsplit(url)
        self.host, self.port, self.root = parts.hostname or "", parts.port or 0, parts.path
        self.origin = f"http://{parts.netloc}"

    def request(
        self, method: str, path: str = "", body: bytes | None = None, **headers: str
    ) -> tuple[int, bytes, HTTPResponse]:
        connection = HTTPConnection(self.host, self.port, timeout=10)
        try:
            values = {"Origin": self.origin} | {name.replace("_", "-"): v for name, v in headers.items()}
            connection.request(method, self.root + path, body, {k: v for k, v in values.items() if v})
            response = connection.getresponse()
            return response.status, response.read(), response
        finally:
            connection.close()

    def offer(self, name: str, size: int) -> dict:
        body = json.dumps({"name": name, "size": size}).encode()
        return json.loads(self.request("POST", "uploads", body, Content_Type="application/json")[1])

    def send(self, name: str, data: bytes) -> int:
        return self.request("PUT", f"uploads/{self.offer(name, len(data))['id']}", data)[0]

    def begin(self, name: str, size: int, data: bytes) -> HTTPConnection:
        """Start a body and leave the connection open."""
        connection = HTTPConnection(self.host, self.port, timeout=10)
        connection.putrequest("PUT", f"{self.root}uploads/{self.offer(name, size)['id']}")
        connection.putheader("Origin", self.origin)
        connection.putheader("Content-Length", str(size))
        connection.endheaders(data)
        return connection


@contextmanager
def network(*addresses: str) -> Iterator[list[LanInterface]]:
    """Offer loopback to the presenter, which only accepts private addresses in production."""
    found = [LanInterface(value, f"Network {value}", IPv4Address(value)) for value in addresses]
    with (
        patch.object(lan, "discover_lan_interfaces", lambda: tuple(found)),
        patch.object(lan, "default_address", lambda: ""),
    ):
        yield found


def png(color: int = 0xFF336699) -> bytes:
    image = QImage(32, 18, QImage.Format.Format_ARGB32)
    image.fill(color)
    buffer = QBuffer()
    buffer.open(QBuffer.OpenModeFlag.WriteOnly)
    if not QImageWriter(buffer, b"png").write(image):
        raise OSError("Could not encode the picture")
    return bytes(buffer.data().data())
