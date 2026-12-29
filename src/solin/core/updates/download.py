"""Bounded streaming and atomic publication of a release manifest's package."""

import asyncio
import hashlib
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO

import aiohttp

from solin.core.http_tasks import Cancellation
from solin.core.releases.compatibility import ReleaseCompatibility
from solin.core.releases.manifest import REQUIRED_ASSETS, ReleaseAsset, asset_filename
from solin.core.tls import https_connector

from .policy import UpdateAction, UpdateInfo
from .target import current_release_target
from .transport import release_response

_SETUP = "SolinUpdate.exe"


def cleanup_pending_update(directory: Path) -> None:
    """Only automatic setup uses this reserved cache entry. Retry locked files next launch."""
    if directory.is_symlink() or directory.is_junction():
        return
    path = directory / _SETUP
    try:
        if not path.is_symlink():
            path.unlink(missing_ok=True)
    except OSError:
        logging.getLogger(__name__).debug("Update setup file is still in use", exc_info=True)


def _validate(info: UpdateInfo) -> None:
    asset = info.asset
    key = asset.platform, asset.architecture, asset.kind
    if (
        not isinstance(info.action, UpdateAction)
        or key not in REQUIRED_ASSETS
        or asset.filename != asset_filename(info.version, *key)
        or info.url != asset.download_url(info.version.tag)
        or type(asset.size) is not int
        or not 0 < asset.size <= 2 * 1024**3
        or current_release_target().compatibility(asset) != ReleaseCompatibility.COMPATIBLE
        or (asset.kind == "dmg") != (info.action == UpdateAction.OPEN)
        or (info.action == UpdateAction.INSTALL and asset.kind != "installer")
    ):
        raise ValueError("Invalid update package or incompatible target")


@dataclass(frozen=True, slots=True)
class VerifiedPackage:
    path: Path
    identity: os.stat_result

    def unchanged(self) -> bool:
        # The event queue may delay the assisted open after atomic publication.
        try:
            current = self.path.lstat()
        except OSError:
            return False
        return (
            os.path.samestat(current, self.identity)
            and current.st_size == self.identity.st_size
            and current.st_mtime_ns == self.identity.st_mtime_ns
        )


def _destination(info: UpdateInfo, directory: Path) -> Path:
    _validate(info)
    if directory.is_symlink() or directory.is_junction():
        raise ValueError("Unsafe update directory")
    return directory / (_SETUP if info.action == UpdateAction.INSTALL else info.asset.filename)


def verify_stream(package: BinaryIO, asset: ReleaseAsset, cancelled: Cancellation) -> None:
    if os.fstat(package.fileno()).st_size != asset.size:
        raise ValueError("Update package size changed")
    digest = hashlib.sha256()
    while chunk := package.read(1024 * 1024):
        if cancelled.is_set():
            raise asyncio.CancelledError
        digest.update(chunk)
    if package.tell() != asset.size or digest.hexdigest() != asset.sha256:
        raise ValueError("Update package content changed")


def cached_package(info: UpdateInfo, directory: Path, cancelled: Cancellation) -> VerifiedPackage:
    """Revalidate the file against the selected release, including after an app restart."""
    path = _destination(info, directory)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Missing or unsafe update package")
    with path.open("rb") as package:
        identity = os.fstat(package.fileno())
        verify_stream(package, info.asset, cancelled)
    verified = VerifiedPackage(path, identity)
    if not verified.unchanged():
        raise ValueError("Update package replaced during verification")
    return verified


async def download_package(
    info: UpdateInfo, directory: Path, cancelled: Cancellation, progress: Callable[[int], None]
) -> VerifiedPackage:
    destination = _destination(info, directory)
    asset = info.asset
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    digest = hashlib.sha256()
    received = last = 0
    partial: Path | None = None
    try:
        async with (
            asyncio.timeout(3600),
            aiohttp.ClientSession(
                connector=https_connector(),
                timeout=aiohttp.ClientTimeout(connect=15, sock_read=15),
                headers={"Accept-Encoding": "identity"},
                auto_decompress=False,
                cookie_jar=aiohttp.DummyCookieJar(),
            ) as session,
            await release_response(session, info.url) as response,
        ):
            if response.status != 200 or response.content_length not in (None, asset.size):
                raise ValueError("Unexpected update response or package length")
            with NamedTemporaryFile(dir=directory, suffix=".part", delete=False) as output:
                partial = Path(output.name)
                async for chunk in response.content.iter_chunked(256 * 1024):
                    if cancelled.is_set():
                        raise asyncio.CancelledError
                    received += len(chunk)
                    if received > asset.size:
                        raise ValueError("Update package exceeds manifest size")
                    output.write(chunk)
                    digest.update(chunk)
                    percent = min(99, received * 100 // asset.size)
                    if percent > last:
                        progress(percent)
                        last = percent
                if received != asset.size or digest.hexdigest() != asset.sha256:
                    raise ValueError("Update integrity verification failed")
                output.flush()
                if os.name == "posix" and asset.kind == "appimage":
                    os.fchmod(output.fileno(), 0o700)
                os.fsync(output.fileno())
                written = os.fstat(output.fileno())
        if cancelled.is_set():
            raise asyncio.CancelledError
        identity = partial.lstat()
        if not os.path.samestat(written, identity) or identity.st_size != asset.size:
            raise ValueError("Update package replaced during verification")
        partial.replace(destination)
        partial = None
        return VerifiedPackage(destination, identity)
    finally:
        if partial is not None:
            partial.unlink(missing_ok=True)
