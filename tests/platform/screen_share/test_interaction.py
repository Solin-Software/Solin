"""Exercise the public worker contract with no native desktop or wall-clock delays."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from solin.platform import screen_share as share
from solin.platform.screen_share import _interaction
from solin.platform.screen_share._contract import Chord, Point, Window

MEETING = Window(1, 42, -1000, 0, 1500, 900)
DIALOG = Window(2, 42, -800, 10, 800, 600)
TARGET = (-300, 250)


class Simulation:
    now = 0.0
    restored = False
    cancelled = False
    position: Point | None = None
    on_snapshot: Callable[[], dict[int, Window] | None]
    owned: Callable[[Window], bool | None]

    def __init__(self) -> None:
        self.shortcuts: list[Chord] = []
        self.clicks: list[Point] = []
        self.warning = Mock()
        self.owned = lambda window: True
        self.on_snapshot = self.snapshot

    def snapshot(self) -> dict[int, Window]:
        if self.shortcuts and not self.clicks:
            return {1: MEETING, 2: DIALOG}
        return {1: MEETING}

    @contextmanager
    def session(self) -> Iterator[None]:
        try:
            yield
        finally:
            self.restored = True

    def cursor(self) -> Point | None:
        return self.position

    def windows(self) -> dict[int, Window] | None:
        return self.on_snapshot()

    def send(self, chord: Chord, cancelled: Callable[[], bool]) -> bool:
        self.shortcuts.append(chord)
        return True

    def owns(self, window: Window, point: Point) -> bool | None:
        assert point == TARGET
        return self.owned(window)

    def double_click(self, point: Point, cancelled: Callable[[], bool]) -> bool:
        self.clicks.append(point)
        return True

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def start(self) -> bool:
        return share.start_share(
            "Alt+S", *TARGET, movement_warning=self.warning, cancelled=lambda: self.cancelled
        )


@pytest.fixture
def desktop(monkeypatch: pytest.MonkeyPatch) -> Simulation:
    sim = Simulation()
    monkeypatch.setattr(share, "_desktop", lambda: sim)
    monkeypatch.setattr(_interaction, "time", SimpleNamespace(monotonic=lambda: sim.now, sleep=sim.sleep))
    return sim


def test_uses_native_signed_coordinates_and_one_toggle(desktop: Simulation) -> None:
    desktop.position = TARGET
    assert share.cursor_position() == TARGET
    assert desktop.start()
    assert desktop.shortcuts == [Chord(("alt",), "S")]
    assert desktop.clicks == [TARGET]
    assert desktop.restored
    desktop.warning.assert_not_called()


@pytest.mark.parametrize("snapshot", [{}, None])
def test_no_zoom_suppresses_both_toggles(
    desktop: Simulation, snapshot: dict[int, Window] | None, caplog: pytest.LogCaptureFixture
) -> None:
    desktop.on_snapshot = lambda: snapshot
    assert not desktop.start()
    assert not share.stop_share("Alt+S")
    assert not desktop.shortcuts
    assert caplog.records


def test_toggle_only_and_missing_shortcut(desktop: Simulation) -> None:
    assert not share.stop_share("")
    assert share.start_share("Alt+S", -1, -1, movement_warning=desktop.warning)
    assert share.stop_share("Alt+S")
    assert len(desktop.shortcuts) == 2 and not desktop.clicks


@pytest.mark.parametrize(
    "candidate",
    [
        MEETING,
        replace(DIALOG, window_class="MonitorNumberIndicatorWnd"),
        replace(DIALOG, width=599),
        replace(DIALOG, x=0),
        replace(DIALOG, x=-1100),
    ],
)
def test_ignores_existing_indicators_small_and_outside_windows(
    desktop: Simulation, candidate: Window
) -> None:
    desktop.on_snapshot = lambda: (
        {1: MEETING, candidate.handle: candidate} if desktop.shortcuts else {1: MEETING}
    )
    assert not desktop.start()
    assert not desktop.clicks


def test_most_specific_receiver_must_stabilize_again_after_occlusion(desktop: Simulation) -> None:
    overlay = replace(MEETING, handle=3)
    desktop.on_snapshot = lambda: {**desktop.snapshot(), 3: overlay} if desktop.shortcuts else {1: MEETING}
    samples = iter([True, True, True, False, True, True, True, True])
    seen: list[int] = []

    def owns(window: Window) -> bool:
        if window == overlay:
            return True
        seen.append(window.handle)
        return next(samples)

    desktop.owned = owns
    assert desktop.start()
    assert seen == [DIALOG.handle] * 8


@pytest.mark.parametrize("failure", [None, False])
@pytest.mark.parametrize("after", [0, 1, 4])
def test_no_click_with_unknown_or_lost_ownership(
    desktop: Simulation, failure: bool | None, after: int
) -> None:
    owned = iter([True] * after)
    desktop.owned = lambda _: next(owned, failure)
    assert not desktop.start()
    assert not desktop.clicks


@pytest.mark.parametrize("change", [dict(x=1), dict(pid=43)])
def test_revalidates_geometry_and_pid_after_delay(desktop: Simulation, change: dict[str, int]) -> None:
    desktop.on_snapshot = lambda: {2: replace(DIALOG, **change)} if desktop.now else desktop.snapshot()
    assert not desktop.start()
    assert not desktop.clicks


@pytest.mark.parametrize(
    ("outcome", "succeeds", "count"),
    [
        ("retry", True, 2),
        ("timeout", False, 2),
        ("unknown", False, 1),
        ("occluded", False, 1),
        ("reused", False, 1),
        ("moved", False, 1),
    ],
)
def test_retries_only_a_verified_same_dialog(
    desktop: Simulation, outcome: str, succeeds: bool, count: int
) -> None:
    def snapshot() -> dict[int, Window] | None:
        if not desktop.clicks or (len(desktop.clicks) == 2 and outcome == "retry"):
            return desktop.snapshot()
        if outcome == "unknown":
            return None
        if outcome == "reused":
            return {2: replace(DIALOG, pid=99)}
        if outcome == "moved":
            return {2: replace(DIALOG, x=1)}
        return {2: DIALOG}

    desktop.on_snapshot = snapshot
    desktop.owned = lambda _: not (desktop.clicks and outcome == "occluded")
    assert desktop.start() is succeeds
    assert desktop.clicks == [TARGET] * count
    assert len(desktop.shortcuts) == 1 and desktop.restored


@pytest.mark.parametrize("phase", ["before", "snapshot", "detect", "delay", "ready", "click"])
def test_cancel_before_dispatch(desktop: Simulation, phase: str) -> None:
    desktop.cancelled = phase == "before"

    def snapshot() -> dict[int, Window]:
        if phase == "snapshot" or (phase == "detect" and desktop.shortcuts):
            desktop.cancelled = True
            return {1: MEETING}
        return desktop.snapshot()

    desktop.on_snapshot = snapshot
    checks = 0

    def owns(_: Window) -> bool:
        nonlocal checks
        checks += 1
        if checks == {"delay": 1, "ready": 2, "click": 5}.get(phase):
            desktop.cancelled = True
        return True

    desktop.owned = owns
    assert not desktop.start()
    assert not desktop.clicks
    assert len(desktop.shortcuts) == int(phase not in {"before", "snapshot"})
    assert desktop.now < 1


@pytest.mark.parametrize(("cancel_after", "exits"), [(1, False), (1, True), (2, True)])
def test_cancellation_confirms_dispatched_click_but_prevents_retry(
    desktop: Simulation, cancel_after: int, exits: bool
) -> None:
    def snapshot() -> dict[int, Window]:
        if not desktop.clicks:
            return desktop.snapshot()
        if len(desktop.clicks) == cancel_after:
            if desktop.cancelled and exits:
                return {1: MEETING}
            desktop.cancelled = True
        return {2: DIALOG}

    desktop.on_snapshot = snapshot
    assert desktop.start() is exits
    assert desktop.clicks == [TARGET] * cancel_after
    assert desktop.restored


def test_fixed_delay_feature_branch_warns_once_even_when_receiver_fails(
    desktop: Simulation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(share, "USE_ZOOM_WINDOW_DETECTION_BEFORE_CLICK", False)
    desktop.position = (0, 0)
    desktop.warning.side_effect = RuntimeError

    def cursor() -> Point:
        return (100, 100) if desktop.shortcuts else (0, 0)

    monkeypatch.setattr(desktop, "cursor", cursor)
    desktop.on_snapshot = lambda: {1: MEETING}
    assert desktop.start()
    desktop.warning.assert_called_once_with()
    assert desktop.clicks == [TARGET]
