"""In-memory GitHub catalog and streaming replies for desktop update tests."""

import json
from threading import get_ident
from urllib.parse import urlsplit

from solin.core.releases.manifest import (
    MANIFEST_FILENAME,
    REQUIRED_ASSETS,
    LocalizedReleaseNotes,
    ReleaseAsset,
    ReleaseManifest,
    asset_filename,
)
from solin.core.releases.version import ReleaseVersion


def version(value: str) -> ReleaseVersion:
    result = ReleaseVersion.parse(value)
    assert result
    return result


class Response:
    def __init__(self, payload: object, status: int = 200, etag: str = "") -> None:
        self.body = json.dumps(payload).encode()
        self.status = status
        self.headers = {"ETag": etag}
        self.content = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    def raise_for_status(self):
        assert self.status == 200

    async def iter_chunked(self, size):
        for offset in range(0, len(self.body), size):
            yield self.body[offset : offset + size]


class Repository:
    def __init__(self) -> None:
        self.catalog: list[dict] = []
        self.manifests: dict[str, dict] = {}
        self.errors: dict[str, int | Exception] = {}
        self.requests: list[str] = []
        self.threads: set[int] = set()
        self.conditional = 0

    def add(self, value: str) -> dict:
        release = version(value)
        manifest = ReleaseManifest(
            release,
            release.tag,
            release.channel,
            "a" * 40,
            tuple(
                ReleaseAsset(*key, asset_filename(release, *key), 2**31, "a" * 64, minimum)
                for key, (_, minimum) in REQUIRED_ASSETS.items()
            ),
            (LocalizedReleaseNotes(release, {"en": f"# {value}", "pt_BR": f"## {value}"}),),
        )
        self.catalog.append(
            {
                "draft": False,
                "prerelease": release.is_beta,
                "tag_name": release.tag,
                "assets": [{"name": asset.filename, "size": asset.size} for asset in manifest.assets]
                + [{"name": MANIFEST_FILENAME, "size": 100}],
            }
        )
        payload = manifest.to_dict()
        self.manifests[release.tag] = payload
        return payload

    async def get(self, url: str, *, headers: dict | None, allow_redirects: bool) -> Response:
        self.threads.add(get_ident())
        assert not allow_redirects
        location = urlsplit(url)
        assert location.scheme == "https"
        catalog = location.hostname == "api.github.com"
        key = "catalog" if catalog else location.path.split("/")[-2]
        self.requests.append(key)
        error = self.errors.get(key)
        if isinstance(error, Exception):
            raise error
        if error:
            return Response(None, error)
        if catalog:
            page = int(url.rsplit("=", 1)[-1])
            etag = f'"{len(self.catalog)}-{page}"'
            if headers and headers.get("If-None-Match") == etag:
                self.conditional += 1
                return Response(None, 304)
            return Response(self.catalog[(page - 1) * 100 : page * 100], etag=etag)
        assert location.hostname == "github.com"
        assert location.path.endswith("/" + MANIFEST_FILENAME)
        return Response(self.manifests[key])
