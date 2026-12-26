"""Bounded raster artwork fetches for the existing thumbnail worker pool."""

from collections.abc import Callable
from http.client import HTTPException
from time import monotonic
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage, QImageReader

from solin.core.tls import https_handler

from ..probe import decode_picture
from ..remote import valid_url

_LIMIT = 8 * 1024 * 1024


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not valid_url(newurl) or (req.type == "https" and not newurl.lower().startswith("https://")):
            raise ValueError("Invalid artwork redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_picture(url: str, cancelled: Callable[[], bool]) -> QImage:
    if cancelled() or not valid_url(url):
        return QImage()
    data = bytearray()
    deadline = monotonic() + 10
    try:
        with build_opener(_Redirect(), https_handler()).open(Request(url), timeout=5) as response:
            length = response.getheader("Content-Length")
            if response.status != 200 or (length and not 0 < int(length) <= _LIMIT):
                return QImage()
            while not cancelled() and monotonic() < deadline:
                chunk = response.read1(64 * 1024)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > _LIMIT:
                    return QImage()
            else:
                return QImage()
            if length and len(data) != int(length):
                return QImage()
    except HTTPError as error:
        error.close()
        return QImage()
    except (HTTPException, OSError, ValueError):
        return QImage()

    buffer = QBuffer()
    buffer.setData(bytes(data))
    if not buffer.open(QIODevice.OpenModeFlag.ReadOnly):
        return QImage()
    reader = QImageReader(buffer)
    if reader.format().data() not in (b"jpeg", b"png", b"webp", b"gif"):
        return QImage()
    size = reader.size()
    if size.isEmpty() or size.width() * size.height() > 24_000_000:
        return QImage()
    return decode_picture(reader, cancelled)
