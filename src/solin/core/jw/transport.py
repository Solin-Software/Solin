"""Bounded blocking HTTPS requests for JW resources. For worker threads only."""

import json
import zlib
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from solin.core.tls import https_handler

_MAX_JSON_BYTES = 8 * 1024**2


def validate_url(url: str) -> None:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (
        any(c in url for c in "\r\n\t\x00\\")
        or parts.scheme != "https"
        or parts.username is not None
        or parts.port not in (None, 443)
        or not any(host == domain or host.endswith("." + domain) for domain in ("jw.org", "jw-cdn.org"))
    ):
        raise ValueError("Invalid JW resource URL")


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_resource(url: str, *, compressed: bool = False):
    """Open a raw response. Only callers that decode gzip may ask for a compressed body."""
    validate_url(url)
    headers = {"User-Agent": "Mozilla/5.0"}
    if compressed:
        headers["Accept-Encoding"] = "gzip"
    try:
        return build_opener(_Redirect(), https_handler()).open(Request(url, headers=headers), timeout=20)
    except HTTPError as exc:
        exc.close()
        raise


def _expand(payload: bytes) -> bytes:
    """Bound the decompressed size too. JSON never starts with the gzip signature."""
    if not payload.startswith(b"\x1f\x8b"):
        return payload
    decoder = zlib.decompressobj(wbits=31)
    try:
        content = decoder.decompress(payload, _MAX_JSON_BYTES + 1)
    except zlib.error as exc:
        raise OSError("Could not decompress JW response") from exc
    if not decoder.eof and len(content) <= _MAX_JSON_BYTES:
        raise OSError("Truncated JW response")
    return content


def read_json(url: str) -> dict:
    try:
        with open_resource(url, compressed=True) as response:
            payload = response.read(_MAX_JSON_BYTES + 1)
    except HTTPError as exc:
        if exc.code in (400, 404):
            return {}
        raise
    except HTTPException as exc:
        raise OSError("Could not read JW response") from exc
    if len(payload) <= _MAX_JSON_BYTES:
        payload = _expand(payload)
    if len(payload) > _MAX_JSON_BYTES:
        raise ValueError("JW response exceeds size limit")
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("Expected a JW response object")
    return data
