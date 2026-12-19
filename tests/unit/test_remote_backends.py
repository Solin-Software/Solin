"""The remote adapters shared by the local-network remote and the hosted meeting's /r page."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

from tests.unit.test_remote_control_controller import _controller


def _backends(tmp_path: Path):
    controller, *_ = _controller(tmp_path, [])
    backends = controller._backends
    calls = {"media": [], "timer": []}
    backends.media.set_active = lambda active: calls["media"].append(active)
    backends.timer.set_active = lambda active: calls["timer"].append(active)
    backends.media.abort_pending_commands = Mock()
    backends.timer.abort_pending_commands = Mock()
    backends.media.clear_runtime_caches = Mock()
    return controller, backends, calls


def test_adapters_follow_the_union_of_every_owners_needs(tmp_path: Path):
    controller, backends, calls = _backends(tmp_path)
    backends.set_active("local-network", media=True, timer=False)
    backends.set_active("hosted-meeting", media=True, timer=True)
    assert calls["media"][-1] is True and calls["timer"][-1] is True
    # The local remote turns its media off: the meeting still needs it.
    backends.set_active("local-network", media=False, timer=False)
    assert calls["media"][-1] is True and calls["timer"][-1] is True
    backends.set_active("hosted-meeting", media=False, timer=False)
    assert calls["media"][-1] is False and calls["timer"][-1] is False
    # Off twice is not repeated.
    count = len(calls["media"])
    backends.set_active("hosted-meeting", media=False, timer=False)
    assert len(calls["media"]) == count
    controller.stop()


def test_activation_is_repeated_so_the_adapters_refresh(tmp_path: Path):
    controller, backends, calls = _backends(tmp_path)
    backends.set_active("local-network", media=True, timer=True)
    backends.set_active("local-network", media=True, timer=True)
    assert calls["media"] == [True, True] and calls["timer"] == [True, True]
    controller.stop()


def test_one_owner_cannot_abort_another_owners_commands(tmp_path: Path):
    controller, backends, _calls = _backends(tmp_path)
    backends.set_active("hosted-meeting", media=True, timer=True)
    backends.abort_pending_commands("local-network")
    backends.clear_runtime_caches("local-network")
    backends.media.abort_pending_commands.assert_not_called()
    backends.media.clear_runtime_caches.assert_not_called()
    backends.set_active("hosted-meeting", media=False, timer=False)
    backends.abort_pending_commands("local-network")
    backends.media.abort_pending_commands.assert_called_once()
    backends.timer.abort_pending_commands.assert_called_once()
    controller.stop()


def test_a_controller_with_shared_backends_does_not_stop_them(tmp_path: Path):
    from dataclasses import replace

    from solin.controllers.remote_control_controller import RemoteControlController

    owner, *_ = _controller(tmp_path, [])
    shared = owner._backends
    guest = RemoteControlController(replace(owner._dependencies, backends=shared), None)
    guest.stop()
    assert not shared.stopped
    owner.stop()
    assert shared.stopped


def test_stopped_backends_ignore_activation(tmp_path: Path):
    controller, backends, calls = _backends(tmp_path)
    backends.stop()
    calls["media"].clear()
    backends.set_active("hosted-meeting", media=True, timer=True)
    assert calls["media"] == []
    controller.stop()
