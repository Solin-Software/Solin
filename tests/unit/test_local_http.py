"""Thread, loop and resource lifetime shared by the services on the local network."""

import asyncio
import threading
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
    result = service.thread.submit(name)
    assert result is not None and result.result(2) == "test-http"
    with pytest.raises(RuntimeError):
        service.thread.start(service.launch)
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
    assert service.thread.is_running
    service.thread.stop()
