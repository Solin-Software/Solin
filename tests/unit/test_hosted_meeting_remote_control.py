"""The meeting side of the remote-control page (/r): command rate limit and scene pictures."""

from __future__ import annotations

from solin.core.hosted_meeting.remote_control import (
    COMMAND_BURST,
    COMMAND_WINDOW_S,
    PICTURE_INTERVAL_S,
    PICTURE_REUSE_S,
    CommandLimiter,
    PictureCache,
    error_result,
)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_device_gets_a_burst_of_commands_then_waits():
    clock = _Clock()
    limiter = CommandLimiter(clock)
    assert all(limiter.allow("phone") for _ in range(COMMAND_BURST))
    assert not limiter.allow("phone")
    # Another device has its own budget.
    assert limiter.allow("tablet")
    clock.now += COMMAND_WINDOW_S + 0.1
    assert limiter.allow("phone")


def test_a_forgotten_device_starts_again():
    limiter = CommandLimiter(_Clock())
    for _ in range(COMMAND_BURST):
        limiter.allow("phone")
    limiter.forget("phone")
    assert limiter.allow("phone")


def test_pictures_are_asked_once_a_minute_per_device_and_shared():
    clock = _Clock()
    cache = PictureCache(clock)
    assert cache.may_ask("phone") and not cache.fresh()
    cache.asked("phone")
    cache.store({"scene-1": "data:image/jpeg;base64,AAAA"})
    assert cache.fresh()
    # The same device again, too soon (a reload): it gets what is there.
    clock.now += 10
    assert not cache.may_ask("phone")
    # Another device a little later reuses the pictures taken for the first.
    assert cache.may_ask("tablet") and cache.fresh()
    clock.now += PICTURE_REUSE_S
    assert not cache.fresh()
    clock.now = 1000.0 + PICTURE_INTERVAL_S
    assert cache.may_ask("phone")
    cache.forget("phone")
    assert cache.may_ask("phone")


def test_stored_pictures_are_a_copy():
    cache = PictureCache(_Clock())
    pictures = {"a": "x"}
    cache.store(pictures)
    pictures["b"] = "y"
    assert cache.pictures == {"a": "x"}


def test_error_result_shape():
    assert error_result("busy", "Wait") == {"ok": False, "error": {"code": "busy", "message": "Wait"}}
