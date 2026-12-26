"""Thread, loop and resource lifetime shared by the services on the local network."""

import asyncio
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AsyncExitStack

import pytest

from solin.core.local_http import HttpThread


class Service:
    def __init__(self, error: Exception | None = None):
        self.error = error
        self.events: list[str] = []
        self.thread = HttpThread("test-http")

    async def launch(self, resources: AsyncExitStack) -> None:
        resources.push_async_callback(self.release)
        self.events.append("open")
        if self.error:
            raise self.error

    async def release(self) -> None:
        self.events.append("close")


def test_work_runs_on_the_owned_loop_until_stop_releases_it():
    service = Service()

    async def name() -> str:
        await asyncio.sleep(0)
        return threading.current_thread().name

    assert service.thread.submit(name) is None
    service.thread.start(service.launch)
    try:
        result = service.thread.submit(name)
        assert result is not None and result.result(2) == "test-http"
        with pytest.raises(RuntimeError):
            service.thread.start(service.launch)
    finally:
        service.thread.stop()
    service.thread.stop()
    assert service.events == ["open", "close"]
    assert not service.thread.is_running
    assert service.thread.submit(name) is None


def test_failed_launch_releases_what_it_opened_and_allows_a_new_start():
    service = Service(OSError("in use"))
    with pytest.raises(RuntimeError) as caught:
        service.thread.start(service.launch)
    assert caught.value.__cause__ is service.error
    assert service.events == ["open", "close"]
    service.error = None
    service.thread.start(service.launch)
    try:
        assert service.thread.is_running
    finally:
        service.thread.stop()


@pytest.mark.parametrize("failed_launch", [True, False])
def test_stop_during_cleanup_waits_without_interrupting_it(failed_launch):
    service = Service()
    error = OSError("in use")
    closing = threading.Event()
    resume = Future[None]()

    async def release() -> None:
        closing.set()
        await asyncio.wrap_future(resume)
        await service.release()

    async def launch(resources: AsyncExitStack) -> None:
        resources.push_async_callback(release)
        if failed_launch:
            raise error

    def serve() -> None:
        service.thread.start(launch)
        service.thread.stop()

    with ThreadPoolExecutor(1) as pool:
        owner = pool.submit(serve)
        try:
            assert closing.wait(5)
            assert not owner.done()
            with pytest.raises(TimeoutError):
                service.thread.stop(timeout_seconds=0)
            assert not service.thread.is_running
            assert service.thread.submit(service.release) is None
            with pytest.raises(RuntimeError):
                service.thread.start(service.launch)
        finally:
            resume.set_result(None)
            service.thread.stop()
        if failed_launch:
            with pytest.raises(RuntimeError) as caught:
                owner.result(5)
            assert caught.value.__cause__ is error
        else:
            owner.result(5)
    assert service.events == ["close"]


def test_stop_cancels_pending_launch_and_releases_its_resources():
    service = Service()
    opening = threading.Event()

    async def launch(resources: AsyncExitStack) -> None:
        await service.launch(resources)
        opening.set()
        await asyncio.Event().wait()

    with ThreadPoolExecutor(1) as pool:
        started = pool.submit(service.thread.start, launch)
        try:
            assert opening.wait(5)
        finally:
            service.thread.stop()
        with pytest.raises(RuntimeError):
            started.result(5)
    assert service.events == ["open", "close"]


def test_start_timeout_joins_the_worker_before_returning():
    service = Service()

    async def launch(resources: AsyncExitStack) -> None:
        await service.launch(resources)
        await asyncio.Event().wait()

    with pytest.raises(TimeoutError, match="starting"):
        service.thread.start(launch, timeout_seconds=0)
    assert service.events in ([], ["open", "close"])
    try:
        service.thread.start(service.launch)
    finally:
        service.thread.stop()


def test_cleanup_failure_reaches_the_owner_and_does_not_prevent_restart():
    service = Service()
    error = OSError("cleanup")

    async def release() -> None:
        raise error

    async def launch(resources: AsyncExitStack) -> None:
        await service.launch(resources)
        resources.push_async_callback(release)

    service.thread.start(launch)
    with pytest.raises(RuntimeError) as caught:
        service.thread.stop()
    assert caught.value.__cause__ is error
    assert service.events == ["open", "close"]
    service.thread.start(service.launch)
    service.thread.stop()


def test_shutdown_collects_pending_submissions_before_closing_the_loop():
    service = Service()
    running = threading.Event()

    async def work() -> None:
        try:
            running.set()
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            service.events.append("cancelled")

    service.thread.start(service.launch)
    try:
        result = service.thread.submit(work)
        assert result is not None and running.wait(5)
    finally:
        service.thread.stop()
    assert result.cancelled()
    assert "cancelled" in service.events
