from __future__ import annotations

import json
from types import SimpleNamespace
from typing import cast

import pytest
from PySide6.QtCore import QByteArray, QProcess
from PySide6.QtGui import QGuiApplication

from solin.features.zoom import service as zoom_service_module
from solin.features.zoom.protocol import (
    PLAYBACK_MICROPHONE,
    PROTOCOL_VERSION,
    RAISED_HANDS,
)
from solin.features.zoom.service import ZoomService, _Request
from solin.features.zoom.state import (
    ParticipantAction,
    ParticipantStepResult,
    ParticipantStepStatus,
    RaisedHandsSnapshot,
    RaisedHandsStatus,
    SequenceResult,
    StepFailure,
)
from tests.support.qt import dispose


@pytest.fixture(scope="module", autouse=True)
def application():
    return QGuiApplication.instance() or QGuiApplication([])


@pytest.fixture
def service():
    service = ZoomService()
    yield service
    service.stop(wait=True)
    dispose(service)


def test_sequences_are_coalesced_and_wait_for_current_probe(service, monkeypatch):
    service._active = True
    service._connected = True
    service._pending = _Request(1, "meeting")
    calls = []
    monkeypatch.setattr(service, "_send", calls.append)
    assert service.request_pre_meeting()
    assert not service.request_pre_meeting()
    assert not service.request_post_meeting()
    assert calls == []
    service._ready = True
    service._receive({"id": 1, "connected": True})
    assert calls == ["pre_meeting"]


def test_old_process_cannot_publish_after_disable(service):
    service._active = True
    service._connected = True
    service._ready = True
    service._pending = _Request(8, "pre_meeting")
    results = []
    service.operation_finished.connect(results.append)
    service.stop()
    service._read(object())
    assert results == [SequenceResult("pre_meeting", cancelled=True)]
    assert not service.is_connected
    assert not service.is_busy


def test_timeout_reports_uncertain_effect_without_repeating_action(service):
    service._active = True
    service._ready = True
    service._pending = _Request(2, "post_meeting")
    results = []
    service.operation_finished.connect(results.append)
    service._timed_out()
    assert results[0].failed_steps[0].code == "worker_timeout"
    assert not service.is_busy


def test_partial_results_are_delivered_once(service):
    service._active = service._ready = True
    service._pending = _Request(3, "pre_meeting")
    results = []
    service.operation_finished.connect(results.append)
    service._receive(
        {
            "id": 3,
            "result": {
                "sequence": "pre_meeting",
                "cancelled": False,
                "failed_steps": [{"step": "video_on", "code": "video_not_changed"}],
            },
        }
    )
    assert len(results) == 1
    assert not results[0].ok
    assert service._pending is None


def test_missing_meeting_result_immediately_disables_connection_state(service):
    service._active = service._ready = service._connected = True
    service._pending = _Request(3, "pre_meeting")
    service._receive({"id": 3, "error": "meeting_not_found"})
    assert not service.is_connected
    assert service.is_enabled


@pytest.mark.parametrize(
    "payload",
    [
        b"not-json\n",
        b'{"id":999,"result":{}}\n',
        b'{"id":3,"result":[]}\n',
        b'{"id":3,"result":{"sequence":"pre_meeting","cancelled":false,"failed_steps":null}}\n',
    ],
)
def test_invalid_worker_reply_completes_pending_operation_as_failure(service, payload):
    service._active = service._ready = True
    service._pending = _Request(3, "pre_meeting")
    retired = []
    process = SimpleNamespace(
        readAllStandardOutput=lambda: QByteArray(payload),
        state=lambda: QProcess.ProcessState.NotRunning,
        deleteLater=lambda: retired.append(True),
    )
    service._process = process
    results = []
    service.operation_finished.connect(results.append)
    service._read(process)
    assert len(results) == 1 and not results[0].ok
    assert results[0].failed_steps[0].code == "worker_failed"
    assert retired == [True]
    assert service._pending is None and not service.is_busy


def test_repeated_worker_failures_back_off_and_success_resets_delay(service):
    service._active = True
    for _ in range(8):
        service._retire(code="worker_failed")
    assert service._poll.interval() == 30000
    service._ready = True
    service._pending = _Request(1, "meeting")
    service._receive({"id": 1, "connected": False})
    assert service._poll.interval() == 1000
    assert service._restart_delay_ms == 1000


@pytest.fixture
def monitor():
    service = ZoomService()
    # Drive the real supervisor using an in-memory process queue.
    messages = []
    service._active = service._ready = True
    service._process = cast(
        QProcess,
        SimpleNamespace(
            write=lambda payload: messages.append(json.loads(payload)) or len(payload),
            state=lambda: QProcess.ProcessState.NotRunning,
            deleteLater=lambda: None,
            waitForFinished=lambda _: True,
        ),
    )
    yield service, messages
    service.stop(wait=True)
    dispose(service)


def _reply(service, messages, **fields):
    service._receive({"id": messages[-1]["id"], **fields})


_PLAYBACK_OWNER = [123, 456]


def test_playback_microphone_reconciles_latest_state_after_pending_commands(
    monitor,
):
    service, messages = monitor
    service.refresh()
    service.set_microphone_demand(True)
    assert [message["command"] for message in messages] == ["meeting"]

    _reply(service, messages, connected=True)
    assert messages[-1]["command"] == PLAYBACK_MICROPHONE
    assert messages[-1]["muted"] is True
    assert not service.is_busy

    service.set_microphone_demand(False)
    service.set_microphone_demand(True)
    service.set_microphone_demand(False)
    assert len(messages) == 2
    _reply(service, messages, owner=_PLAYBACK_OWNER)
    assert messages[-1]["muted"] is False
    _reply(service, messages, owner=None)
    assert len(messages) == 3

    service.set_microphone_demand(True)
    assert messages[-1]["muted"] is True
    _reply(service, messages, owner=_PLAYBACK_OWNER)
    service.set_microphone_demand(False)
    assert messages[-1]["muted"] is False
    _reply(service, messages, owner=None)


def test_playback_microphone_retries_a_failed_restore_without_retrying_immediately(
    monitor,
    monkeypatch,
):
    clock = [0.0]
    monkeypatch.setattr(zoom_service_module, "monotonic", lambda: clock[0])
    service, messages = monitor
    service.refresh()
    _reply(service, messages, connected=True)
    service.set_microphone_demand(True)
    _reply(service, messages, owner=_PLAYBACK_OWNER)
    service.set_microphone_demand(False)
    failed_restore = messages[-1]
    _reply(service, messages, error="microphone_not_changed")
    assert messages[-1] == failed_restore

    service.refresh()
    assert messages[-1]["command"] == "meeting"
    _reply(service, messages, connected=True)
    clock[0] += 60
    service.refresh()
    assert messages[-1]["command"] == PLAYBACK_MICROPHONE
    assert messages[-1]["muted"] is False
    assert messages[-1]["owner"] == _PLAYBACK_OWNER
    _reply(service, messages, owner=None)
    service.refresh()
    assert messages[-1]["command"] == "meeting"


@pytest.mark.parametrize("playing_after_restart", [False, True])
def test_cancelling_another_action_preserves_playback_mute_until_restored(
    monitor,
    monkeypatch,
    playing_after_restart,
):
    service, messages = monitor
    service.refresh()
    _reply(service, messages, connected=True)
    service.set_microphone_demand(True)
    _reply(service, messages, owner=_PLAYBACK_OWNER)

    worker = service._process
    killed = []
    worker.kill = lambda: killed.append(True)
    worker.state = lambda: QProcess.ProcessState.Running
    results = []
    service.operation_finished.connect(results.append)
    assert service.request_pre_meeting()
    service.cancel()
    assert killed == [True]
    assert results == [SequenceResult("pre_meeting", cancelled=True)]

    if not playing_after_restart:
        service.set_microphone_demand(False)
    replacement = SimpleNamespace(
        write=worker.write,
        state=lambda: QProcess.ProcessState.NotRunning,
        deleteLater=lambda: None,
        waitForFinished=lambda _: True,
    )
    monkeypatch.setattr(service, "_launch", lambda: setattr(service, "_process", replacement))
    worker.exitStatus = lambda: QProcess.ExitStatus.CrashExit
    service._exited(worker)
    service.refresh()
    service._receive({"ready": PROTOCOL_VERSION})
    _reply(service, messages, connected=True)

    if playing_after_restart:
        assert messages[-1]["muted"] is True
        assert messages[-1]["owner"] == _PLAYBACK_OWNER
        _reply(service, messages, owner=_PLAYBACK_OWNER)
        service.set_microphone_demand(False)
    assert messages[-1]["command"] == PLAYBACK_MICROPHONE
    assert messages[-1]["muted"] is False
    assert messages[-1]["owner"] == _PLAYBACK_OWNER
    _reply(service, messages, owner=None)

    service.set_microphone_demand(True)
    assert messages[-1]["owner"] is None


@pytest.mark.parametrize(
    ("exit_code", "exit_status", "should_restore"),
    [
        (0, QProcess.ExitStatus.NormalExit, False),
        (1, QProcess.ExitStatus.NormalExit, True),
        (0, QProcess.ExitStatus.CrashExit, True),
    ],
)
def test_zoom_disable_waits_for_worker_and_only_discards_confirmed_restores(
    monitor,
    monkeypatch,
    exit_code,
    exit_status,
    should_restore,
):
    service, messages = monitor
    service.refresh()
    _reply(service, messages, connected=True)
    service.set_microphone_demand(True)
    _reply(service, messages, owner=_PLAYBACK_OWNER)

    replacement = service._process
    events = []
    worker = SimpleNamespace(
        state=lambda: QProcess.ProcessState.Running,
        closeWriteChannel=lambda: events.append("eof"),
        exitCode=lambda: exit_code,
        exitStatus=lambda: exit_status,
        deleteLater=lambda: None,
    )
    service._process = worker

    def launch():
        events.append("launch")
        service._process = replacement

    monkeypatch.setattr(service, "_launch", launch)
    service.stop()
    service.set_microphone_demand(False)
    service.start()
    assert events == ["eof"]
    service._exited(worker)
    assert events == ["eof", "launch"]
    service._receive({"ready": PROTOCOL_VERSION})
    probe = messages[-1]
    assert probe["command"] == "meeting"
    _reply(service, messages, connected=True)
    if should_restore:
        assert messages[-1]["command"] == PLAYBACK_MICROPHONE
        assert messages[-1]["muted"] is False
        assert messages[-1]["owner"] == _PLAYBACK_OWNER
    else:
        assert messages[-1] == probe


_REFERENCE = "12345678" * 4


def _ready():
    return {
        "status": "ready",
        "hands": [{"name": "Participant", "audio": "muted", "reference": _REFERENCE}],
        "chronological": True,
        "error": None,
    }


def test_raised_hands_opens_once_then_pauses_and_resumes_passively(monitor):
    service, messages = monitor
    assert service.set_raised_hands_monitoring(True)
    assert service.set_raised_hands_monitoring(True)
    assert len(messages) == 1
    assert messages[-1]["command"] == "meeting"
    _reply(service, messages, connected=True)
    assert messages[-1]["command"] == RAISED_HANDS
    assert messages[-1]["open_panel"] is True

    _reply(service, messages, snapshot=_ready())
    assert service._poll.interval() == 1500
    assert service.raised_hands_snapshot.hands
    service.refresh()
    assert messages[-1]["open_panel"] is False
    before = len(messages)
    service.refresh()
    assert len(messages) == before
    _reply(service, messages, error="panel_closed")
    assert service._poll.interval() == 5000
    assert service.raised_hands_snapshot == RaisedHandsSnapshot(RaisedHandsStatus.PANEL_CLOSED)
    assert not service.request_participant_action(ParticipantAction.LOWER_HAND, _REFERENCE)

    service.refresh()
    assert messages[-1]["open_panel"] is False
    _reply(service, messages, snapshot=_ready())
    assert service._poll.interval() == 1500
    assert service.raised_hands_snapshot.hands


def test_monitor_discards_previous_activation_reply(monitor):
    service, messages = monitor
    service._set_connected(True)
    assert service.set_raised_hands_monitoring(True)
    assert service.set_raised_hands_monitoring(False)
    assert service.raised_hands_snapshot.status is RaisedHandsStatus.INACTIVE
    assert service.set_raised_hands_monitoring(True)
    _reply(service, messages, snapshot=_ready())
    assert not service.raised_hands_snapshot.hands
    assert messages[-1]["open_panel"] is True


def test_monitor_does_not_reopen_after_losing_a_meeting(monitor):
    service, messages = monitor
    service._set_connected(True)
    assert service.set_raised_hands_monitoring(True)
    _reply(service, messages, error="meeting_not_found")
    assert service.raised_hands_snapshot.status is RaisedHandsStatus.NO_MEETING
    service.refresh()
    assert messages[-1]["command"] == "meeting"
    _reply(service, messages, connected=True)
    service.refresh()
    assert messages[-1]["command"] == RAISED_HANDS
    assert messages[-1]["open_panel"] is False


@pytest.mark.parametrize("lost_target", [False, True])
def test_participant_action_queues_behind_probe_and_checks_latest_target(monitor, lost_target):
    service, messages = monitor
    service._set_connected(True)
    assert service.set_raised_hands_monitoring(True)
    _reply(service, messages, snapshot=_ready())
    service.refresh()
    assert service.request_participant_action(ParticipantAction.LOWER_HAND, _REFERENCE)
    assert not service.request_pre_meeting()
    assert not service.request_participant_action(ParticipantAction.REQUEST_UNMUTE, _REFERENCE)
    assert messages[-1]["command"] == RAISED_HANDS
    results = []
    service.participant_action_finished.connect(results.append)

    if lost_target:
        _reply(service, messages, error="panel_closed")
        assert messages[-1]["command"] == RAISED_HANDS
        assert results[0].failure.code == "participant_changed"
        assert not service.is_busy
    else:
        _reply(service, messages, snapshot=_ready())
        assert messages[-1]["command"] == "lower_hand"
        assert messages[-1]["reference"] == _REFERENCE
        assert service.is_busy


def test_worker_timeout_keeps_verified_participant_steps(monitor):
    service, messages = monitor
    service._set_connected(True)
    assert service.set_raised_hands_monitoring(True)
    _reply(service, messages, snapshot=_ready())
    assert service.request_participant_action(ParticipantAction.MUTE_AND_LOWER, _REFERENCE)
    _reply(service, messages, participant_step={"step": "mute", "status": "changed"})
    results = []
    service.participant_action_finished.connect(results.append)

    service._timed_out()

    assert not service.is_busy
    assert service.raised_hands_snapshot == RaisedHandsSnapshot(
        RaisedHandsStatus.UNAVAILABLE, error="worker_timeout"
    )
    assert len(results) == 1
    assert results[0].completed_steps == (ParticipantStepResult("mute", ParticipantStepStatus.CHANGED),)
    assert results[0].failure == StepFailure("worker", "worker_timeout")
    assert [r["command"] for r in messages].count("mute_and_lower") == 1


def test_loss_during_probe_cancels_queued_sequence(monitor):
    service, messages = monitor
    service._set_connected(True)
    service.refresh()
    results = []
    service.operation_finished.connect(results.append)
    assert service.request_pre_meeting()
    _reply(service, messages, connected=False)
    assert not service.is_busy
    assert len(messages) == 1
    assert results[0].failed_steps[0].code == "meeting_not_found"


def test_shutdown_waits_for_terminated_worker_to_exit(service):
    waits = []
    worker = SimpleNamespace(
        state=lambda: QProcess.ProcessState.Running,
        kill=lambda: None,
        waitForFinished=lambda ms: waits.append(ms) or True,
        exitStatus=lambda: QProcess.ExitStatus.CrashExit,
        deleteLater=lambda: None,
    )
    service._process = worker
    service.stop()
    assert not waits
    service.stop(wait=True, timeout=1)
    service._exited(worker)
    assert 0 < waits[0] <= 1000
    assert not service.running
