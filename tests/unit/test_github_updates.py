"""GitHub release metadata contracts using deterministic, streamed HTTP replies."""

import asyncio

import aiohttp
import pytest

from solin.core.releases.channel import UpdateChannel
from solin.core.releases.compatibility import ReleaseTarget
from solin.core.releases.manifest import MAX_MANIFEST_BYTES
from solin.core.updates.github import GitHubReleases, ReleaseQueryError
from tests.support.releases import Repository, Response, version

_TARGET = ReleaseTarget("windows", "x86_64", "10.0.22631")


@pytest.fixture
def repository(monkeypatch):
    repo = Repository()
    monkeypatch.setattr(aiohttp.ClientSession, "get", repo.get)
    return repo


def test_paginated_catalog_deduplicates_filters_and_reuses_validated_metadata(repository, tmp_path):
    repository.catalog.extend([{"draft": True}] * 100)
    repository.add("26.32.0")
    repository.add("26.33.0b2")
    repository.catalog.append(repository.catalog[-1])
    (tmp_path / "page-1.json").write_text("invalid")
    current = version("26.31.0")
    stable = asyncio.run(GitHubReleases(tmp_path).discover(current, UpdateChannel.STABLE, _TARGET))
    assert [m.tag for m in stable] == ["26.32.0"]
    page = asyncio.run(GitHubReleases(tmp_path).history(True))
    assert [m.tag for m in page.items] == ["26.33.0-beta.2", "26.32.0"]
    assert repository.conditional == 2
    assert repository.requests.count("26.32.0") == 1


@pytest.mark.parametrize(
    "invalid", ["draft", "prerelease", "tag", "missing", "size", "duplicate", "schema", "wrong", "404"]
)
def test_inconsistent_releases_are_skipped_before_filling_page(repository, tmp_path, invalid):
    for index in range(6):
        repository.add(f"26.32.{index}")
    item = repository.catalog[-1]
    if invalid in {"draft", "prerelease"}:
        item[invalid] = True
    elif invalid == "tag":
        item["tag_name"] = "v26.32.5"
    elif invalid == "missing":
        item["assets"].pop()
    elif invalid == "size":
        item["assets"][0]["size"] += 1
    elif invalid == "duplicate":
        item["assets"].append(item["assets"][0])
    elif invalid == "schema":
        repository.manifests["26.32.5"]["schema_version"] = 99
    elif invalid == "wrong":
        repository.manifests["26.32.5"] = repository.manifests["26.32.0"]
    else:
        repository.errors["26.32.5"] = 404
    page = asyncio.run(GitHubReleases(tmp_path).history(False))
    assert [m.tag for m in page.items] == [f"26.32.{i}" for i in reversed(range(5))]
    assert not page.remaining


def test_return_to_stable_searches_only_until_compatible_manifest(repository, tmp_path):
    repository.add("26.30.0")
    repository.add("26.31.0")
    latest = repository.add("26.32.0")
    for asset in latest["assets"]:
        asset["minimum_os"] = "12"
    asyncio.run(GitHubReleases(tmp_path).discover(version("26.33.0b1"), UpdateChannel.STABLE, _TARGET))
    assert repository.requests == ["catalog", "26.32.0", "26.31.0"]


@pytest.mark.parametrize("status", [403, 429])
@pytest.mark.parametrize("location", ["catalog", "26.32.0"])
def test_rate_limit_blocks_later_checks_without_reporting_current(repository, tmp_path, status, location):
    repository.add("26.32.0")
    repository.errors[location] = status
    with pytest.raises(ReleaseQueryError):
        asyncio.run(GitHubReleases(tmp_path).history(False))
    repository.errors.clear()
    previous = list(repository.requests)
    with pytest.raises(ReleaseQueryError):
        asyncio.run(GitHubReleases(tmp_path).discover(version("26.31.0"), UpdateChannel.STABLE, _TARGET))
    assert repository.requests == previous


def test_lookahead_failure_keeps_completed_page_and_snapshot(repository, tmp_path):
    for index in range(7):
        repository.add(f"26.32.{index}")
    repository.errors["26.32.1"] = TimeoutError()
    client = GitHubReleases(tmp_path)
    page = asyncio.run(client.history(False))
    assert len(page.items) == 5
    repository.errors.clear()
    repository.add("26.33.0")
    assert asyncio.run(client.history(False)).items[0].tag == "26.33.0"
    tail = asyncio.run(client.history(False, page.remaining))
    assert [m.tag for m in tail.items] == ["26.32.1", "26.32.0"]
    assert not tail.remaining


def test_read_only_cache_allows_history_continuation(repository, tmp_path):
    for index in range(6):
        repository.add(f"26.32.{index}")
    directory = tmp_path / "not-a-directory"
    directory.touch()
    client = GitHubReleases(directory)
    first = asyncio.run(client.history(False))
    last = asyncio.run(client.history(False, first.remaining))
    assert len(first.items) == 5 and len(last.items) == 1


@pytest.mark.parametrize("response", [Response("", 304), Response({}), Response("x" * MAX_MANIFEST_BYTES)])
def test_invalid_catalog_is_an_error(monkeypatch, tmp_path, response):
    async def get(*args, **kwargs):
        return response

    monkeypatch.setattr(aiohttp.ClientSession, "get", get)
    with pytest.raises(ReleaseQueryError):
        asyncio.run(GitHubReleases(tmp_path).history(False))
