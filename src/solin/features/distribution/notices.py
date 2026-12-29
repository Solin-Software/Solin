"""Bounded, plain-text notices from the Solin v1 endpoint."""

import json
import sys
from dataclasses import dataclass

import aiohttp

from solin.core.external_links import action_url
from solin.core.releases.runtime import is_packaged
from solin.core.releases.version import ReleaseVersion
from solin.core.tls import https_connector
from solin.version import VERSION

LIMIT = 500
_MAX_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Notice:
    key: str
    severity: str
    title: str
    detail: str
    url: str
    label: str


def _text(value: object, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def parse(payload: object, language: str) -> tuple[Notice, ...]:
    if not isinstance(payload, dict) or payload.get("version", 1) != 1:
        raise ValueError("Invalid notice envelope")
    items = payload.get("notifications")
    if not isinstance(items, list):
        raise ValueError("Missing notice collection")
    notices: dict[str, Notice] = {}
    # The v1 endpoint sends oldest first. Bound the inbox to the newest valid deliveries.
    for item in reversed(items):
        if not isinstance(item, dict):
            continue
        key = item.get("id")
        if isinstance(key, int) and not isinstance(key, bool):
            key = str(key)
        if not isinstance(key, str) or not key.strip() or len(key) > 256 or key.strip() in notices:
            continue
        key = key.strip()
        content = item.get("content")
        if not isinstance(content, dict):
            continue
        for localized in (content.get(language), content.get("E"), *content.values()):
            if isinstance(localized, dict) and (title := _text(localized.get("title"), 300)):
                action = item.get("action")
                action = action if isinstance(action, dict) else {}
                kind = item.get("type")
                notices[key] = Notice(
                    key,
                    kind if kind in ("warning", "error") else "info",
                    title,
                    _text(localized.get("detail"), 16000),
                    action_url(action.get("url")),
                    _text(action.get("label"), 100),
                )
                break
        if len(notices) >= LIMIT:
            break
    return tuple(notices.values())


async def fetch(installation: str, language: str) -> tuple[Notice, ...]:
    host = "https://solin.run" if is_packaged() else "http://localhost:5000"
    version = ReleaseVersion.parse(VERSION)
    if not version:
        raise ValueError("Invalid application version")
    platform = {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform)
    params = dict(id=installation, v=version.notification_version, platform=platform, lang=language)
    headers = {"Accept": "application/json", "User-Agent": f"Solin/{VERSION}"}
    async with (
        aiohttp.ClientSession(
            connector=https_connector(), headers=headers, cookie_jar=aiohttp.DummyCookieJar()
        ) as session,
        session.get(f"{host}/v1/notifications", params=params, allow_redirects=False) as response,
    ):
        if response.status != 200:
            raise ValueError("Notification request failed")
        data = bytearray()
        async for chunk in response.content.iter_chunked(65536):
            data.extend(chunk)
            if len(data) > _MAX_BYTES:
                raise ValueError("Notification payload too large")
        return parse(json.loads(data), language)
