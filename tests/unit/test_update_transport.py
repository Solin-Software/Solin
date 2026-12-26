"""Trust boundaries shared by release metadata and package downloads."""

import asyncio
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest

from solin.core.http_tasks import Cancellation
from solin.core.updates.transport import release_response

_URL = "https://github.com/Solin-Software/Solin/releases/download/26.36.0/test"
_SIGNED = "https://release-assets.githubusercontent.com/asset?token=sensitive"


@pytest.mark.parametrize(
    "location",
    [
        "http://release-assets.githubusercontent.com/asset",
        "https://release-assets.githubusercontent.com.example.org/asset",
        "https://user@release-assets.githubusercontent.com/asset",
        "https://[invalid",
        "/asset",
    ],
)
def test_unsafe_redirect_is_closed_without_a_second_request(location):
    redirect = Mock(status=302, headers={"Location": location})
    session = Mock(get=AsyncMock(return_value=redirect))
    with pytest.raises(aiohttp.ClientError):
        asyncio.run(release_response(session, _URL))
    assert session.get.await_count == 1
    redirect.close.assert_called_once()


def test_signed_url_receives_no_caller_headers_and_cannot_redirect_again():
    redirect = Mock(status=302, headers={"Location": _SIGNED})
    extra = Mock(status=307, headers={"Location": _URL})
    session = Mock(get=AsyncMock(side_effect=[redirect, extra]))
    with pytest.raises(aiohttp.ClientError):
        asyncio.run(release_response(session, _URL, headers={"If-None-Match": "cached"}))
    assert session.get.await_count == 2
    first, second = session.get.await_args_list
    assert first.kwargs["headers"] == {"If-None-Match": "cached"}
    assert not second.kwargs.get("headers") and second.args == (_SIGNED,)
    assert not first.kwargs["allow_redirects"] and not second.kwargs["allow_redirects"]
    extra.close.assert_called_once()


def test_only_the_caller_closes_the_final_response():
    redirect = Mock(status=302, headers={"Location": _SIGNED})
    success = Mock(status=200)
    session = Mock(get=AsyncMock(side_effect=[redirect, success]))
    assert asyncio.run(release_response(session, _URL)) is success
    redirect.close.assert_called_once()
    success.close.assert_not_called()


def test_cancelled_before_worker_entry_does_not_begin_io():
    cancellation = Cancellation()
    operation = AsyncMock()
    cancellation.cancel()
    with pytest.raises(asyncio.CancelledError):
        cancellation.run(operation())
    operation.assert_not_awaited()
