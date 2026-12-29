"""Worker-owned GitHub release queries with a shared conditional disk cache."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path

import aiohttp

from solin.core.atomic import write_bytes_atomic
from solin.core.releases.channel import UpdateChannel
from solin.core.releases.compatibility import ReleaseCompatibility, ReleaseTarget
from solin.core.releases.manifest import (
    MANIFEST_FILENAME,
    MAX_MANIFEST_BYTES,
    RELEASE_REPOSITORY,
    ReleaseManifest,
    release_asset_url,
)
from solin.core.releases.version import ReleaseVersion
from solin.core.tls import https_connector

from .policy import is_update_candidate
from .transport import release_response

_API = f"https://api.github.com/repos/{RELEASE_REPOSITORY}/releases"
_MAX_LIST_PAGES = 10
_HISTORY_SIZE = 5
_LOG = logging.getLogger(__name__)


class ReleaseQueryError(ValueError):
    """The result cannot be trusted as a successful check."""


class _InvalidMetadata(ReleaseQueryError):
    pass


@dataclass(frozen=True, slots=True)
class PublishedRelease:
    version: ReleaseVersion
    assets: dict[str, int]

    @classmethod
    def parse(cls, release: object) -> PublishedRelease | None:
        if not isinstance(release, dict) or release.get("draft") is not False:
            return None
        tag = release.get("tag_name")
        version = ReleaseVersion.from_tag(tag) if isinstance(tag, str) else None
        if version is None or release.get("prerelease") is not version.is_beta:
            return None
        assets = release.get("assets")
        if not isinstance(assets, list):
            return None
        sizes = {}
        for asset in assets:
            if not isinstance(asset, dict):
                return None
            name, size = asset.get("name"), asset.get("size")
            if not isinstance(name, str) or type(size) is not int or name in sizes:
                return None
            sizes[name] = size
        if not 0 < sizes.get(MANIFEST_FILENAME, 0) <= MAX_MANIFEST_BYTES:
            return None
        return cls(version, sizes)

    def validate(self, payload: object) -> ReleaseManifest | None:
        manifest = ReleaseManifest.parse(payload)
        if manifest is None or manifest.version != self.version:
            return None
        if any(self.assets.get(asset.filename) != asset.size for asset in manifest.assets):
            return None
        return manifest


# Keep the remaining catalog in the requesting window's lifetime. A new check
# cannot reorder or invalidate a history continuation.
type HistoryCursor = tuple[PublishedRelease, ...]


@dataclass(frozen=True, slots=True)
class HistoryPage:
    items: tuple[ReleaseManifest, ...]
    remaining: HistoryCursor


def _read(path: Path) -> object:
    try:
        with path.open("rb") as file:
            data = file.read(MAX_MANIFEST_BYTES + 1024)
        return json.loads(data)
    except (OSError, ValueError, RecursionError):
        return None


def _write(path: Path, payload: object) -> None:
    try:
        write_bytes_atomic(path, json.dumps(payload, separators=(",", ":")).encode())
    except OSError:
        _LOG.debug("Could not save update metadata", exc_info=True)


class GitHubReleases:
    """One client shared by serialized check and history jobs."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._backoff = directory / "retry-after.json"
        self._retry_after = 0.0

    async def _request(
        self, session: aiohttp.ClientSession, url: str, *, etag: str = ""
    ) -> tuple[int, str, object]:
        headers = {"If-None-Match": etag} if etag else {}
        response = (
            await session.get(url, headers=headers, allow_redirects=False)
            if url.startswith(_API)
            else await release_response(session, url)
        )
        async with response:
            status = response.status
            if status in (403, 429):
                self._retry_after = time.time() + 3600
                _write(self._backoff, self._retry_after)
                raise ReleaseQueryError("GitHub release queries are rate limited")
            if status in (304, 404, 410):
                return status, "", None
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                if len(data) + len(chunk) > MAX_MANIFEST_BYTES:
                    raise _InvalidMetadata("Release metadata exceeds the size limit")
                data.extend(chunk)
            try:
                return status, response.headers.get("ETag", ""), json.loads(data)
            except (ValueError, RecursionError) as error:
                raise _InvalidMetadata("Invalid release metadata JSON") from error

    async def _catalog_page(self, session: aiohttp.ClientSession, page: int) -> list:
        path = self._directory / f"page-{page}.json"
        cached = _read(path)
        etag = ""
        if isinstance(cached, dict) and isinstance(cached.get("items"), list):
            value = cached.get("etag")
            if isinstance(value, str) and value.isprintable():
                etag = value
        status, new_tag, items = await self._request(session, f"{_API}?per_page=100&page={page}", etag=etag)
        if status == 304 and etag and isinstance(cached, dict):
            return cached["items"]
        if status != 200 or not isinstance(items, list):
            raise _InvalidMetadata("Invalid release catalog")
        if new_tag:
            _write(path, {"etag": new_tag, "items": items})
        return items

    async def _catalog(self, session: aiohttp.ClientSession) -> HistoryCursor:
        releases: dict[ReleaseVersion, PublishedRelease] = {}
        for page in range(1, _MAX_LIST_PAGES + 1):
            items = await self._catalog_page(session, page)
            for item in items:
                release = PublishedRelease.parse(item)
                if release is not None:
                    releases.setdefault(release.version, release)
            if len(items) < 100:
                break
        return tuple(releases[v] for v in sorted(releases, reverse=True))

    async def _manifest(
        self, session: aiohttp.ClientSession, release: PublishedRelease
    ) -> ReleaseManifest | None:
        tag = release.version.tag
        path = self._directory / f"{tag}.json"
        cached = release.validate(_read(path))
        if cached is not None:
            return cached
        try:
            status, _, payload = await self._request(session, release_asset_url(tag, MANIFEST_FILENAME))
        except _InvalidMetadata:
            return None
        if status in (404, 410):
            return None
        if status != 200:
            raise ReleaseQueryError("Unexpected release manifest response")
        manifest = release.validate(payload)
        if manifest is not None:
            _write(path, payload)
        return manifest

    def _session(self) -> aiohttp.ClientSession:
        retry = _read(self._backoff)
        if isinstance(retry, (float, int)) and self._retry_after < retry <= time.time() + 3600:
            self._retry_after = retry
        if self._retry_after > time.time():
            raise ReleaseQueryError("GitHub release queries are rate limited")
        return aiohttp.ClientSession(
            connector=https_connector(),
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "Solin-update-check",
                "Accept-Encoding": "identity",
            },
            auto_decompress=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=5, ceil_threshold=6),
        )

    async def discover(
        self, current: ReleaseVersion, channel: UpdateChannel, target: ReleaseTarget
    ) -> list[ReleaseManifest]:
        async with self._session() as session:
            candidates = []
            compatible = False
            for release in await self._catalog(session):
                if not is_update_candidate(release.version, current_version=current, channel=channel):
                    continue
                # Older stables only matter when returning from a beta and
                # no compatible package has been found yet.
                if release.version < current and compatible:
                    break
                manifest = await self._manifest(session, release)
                if manifest is not None:
                    candidates.append(manifest)
                    asset = target.matching_asset(manifest.assets)
                    compatible |= target.compatibility(asset) == ReleaseCompatibility.COMPATIBLE
            return candidates

    async def history(self, include_beta: bool, cursor: HistoryCursor | None = None) -> HistoryPage:
        async with self._session() as session:
            if cursor is None:
                cursor = tuple(
                    r for r in await self._catalog(session) if include_beta or not r.version.is_beta
                )
            items = []
            for index, release in enumerate(cursor):
                try:
                    manifest = await self._manifest(session, release)
                except (aiohttp.ClientError, TimeoutError):
                    if len(items) < _HISTORY_SIZE:
                        raise
                    # Defer transient lookahead failures to the continuation.
                    return HistoryPage(tuple(items), cursor[index:])
                if manifest is None:
                    continue
                if len(items) == _HISTORY_SIZE:
                    return HistoryPage(tuple(items), cursor[index:])
                items.append(manifest)
            return HistoryPage(tuple(items), ())
