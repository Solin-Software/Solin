"""GitHub release asset redirects."""

from urllib.parse import urlsplit

import aiohttp

_ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}


async def release_response(
    session: aiohttp.ClientSession, url: str, *, headers: dict[str, str] | None = None
) -> aiohttp.ClientResponse:
    """Follow one GitHub asset redirect. The caller owns the returned response."""
    response = await session.get(url, headers=headers, allow_redirects=False)
    if response.status not in (301, 302, 303, 307, 308):
        return response
    location = response.headers.get("Location", "")
    response.close()
    try:
        target = urlsplit(location)
    except ValueError:
        raise aiohttp.ClientError("Invalid release asset redirect") from None
    if target.scheme != "https" or target.netloc not in _ASSET_HOSTS:
        raise aiohttp.ClientError("Unexpected release asset redirect")
    response = await session.get(location, allow_redirects=False)
    if 300 <= response.status < 400 and response.status != 304:
        response.close()
        raise aiohttp.ClientError("Unexpected second release asset redirect")
    return response
