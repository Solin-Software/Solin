"""Qualify both HTTPS adapters without opening a profile or sending credentials."""

import asyncio
import json
from collections.abc import Sequence
from http.client import HTTPException
from urllib.error import URLError
from urllib.request import OpenerDirector, Request

import aiohttp

from solin.core.tls import https_connector, https_handler

_URL = "https://api.github.com/"
_TIMEOUT = 8


def _blocking() -> int:
    # Only HTTPS. No proxies, redirects, cookies or HTTP status handling.
    opener = OpenerDirector()
    opener.add_handler(https_handler())
    with opener.open(Request(_URL, method="HEAD"), timeout=_TIMEOUT) as response:
        return response.status


async def _async() -> int:
    async with (
        asyncio.timeout(_TIMEOUT),
        aiohttp.ClientSession(connector=https_connector()) as session,
        session.head(_URL, allow_redirects=False) as response,
    ):
        return response.status


def main(arguments: Sequence[str]) -> int:
    if list(arguments) != ["--verify-https-runtime"]:
        return 2
    report: dict[str, object] = {"schema": "solin.https.v1"}
    try:
        report["urllib"] = _blocking()
        report["aiohttp"] = asyncio.run(_async())
    except (OSError, HTTPException, aiohttp.ClientError) as error:
        cause = error.reason if isinstance(error, URLError) else error
        report["error"] = type(cause).__name__
    print(json.dumps(report), flush=True)
    return 1 if "error" in report else 0
