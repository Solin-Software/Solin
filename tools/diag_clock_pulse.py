"""Trace the real Qt Quick hand pulse or pause its autonomous animation."""

import os
from time import monotonic

import pytest


@pytest.fixture(autouse=True)
def observe_manual_pulse(request, monkeypatch):
    if request.node.name != "test_manual_alert_only_pulses_the_hand_and_respects_reduced_motion":
        return
    module = request.module
    clock, widget, root = request.getfixturevalue("projection")
    show = clock.show_alert
    start = monotonic()
    scales = []
    first_pulse = None
    mode = os.environ.get("SOLIN_CLOCK_PULSE_PROBE", "freeze")

    def event(**payload):
        nonlocal first_pulse
        show(**payload)
        if payload.get("kind") != "manual" or first_pulse is not None:
            return
        hand = module._named_item(root, "clockHandAlertManual")
        first_pulse = next(child for child in hand.children() if child.inherits("QQuickAbstractAnimation"))
        hand.scaleChanged.connect(lambda: scales.append((round(monotonic() - start, 3), hand.scale())))
        print(
            f"Pulse starts: running={first_pulse.property('running')}, exposed={widget.windowHandle().isExposed()}",
            flush=True,
        )
        if mode == "freeze":
            assert first_pulse.setProperty("paused", True)
            assert first_pulse.property("paused")
            print("Paused autonomous Qt Quick pulse before the test sampled it", flush=True)

    monkeypatch.setattr(clock, "show_alert", event)
    yield
    print(f"Pulse scale updates: {len(scales)}, first={scales[:4]}, last={scales[-4:]}", flush=True)
