"""Worker protocol and lifetime tests with no native desktop or COM access."""

import ctypes
import io
import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from solin.features.zoom.protocol import MAX_MESSAGE_BYTES, PROTOCOL_VERSION, parse_snapshot
from solin.features.zoom.state import RaisedHandsSnapshot, RaisedHandsStatus, ZoomAutomationError
from solin.platform.windows.zoom import controls, native, participants, worker


def test_worker_rejects_unsupported_platform_before_loading_dlls(monkeypatch):
    monkeypatch.setattr(worker, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setenv("SOLIN_ZOOM_PARENT_PID", "1")
    assert worker.main() == 1
    with pytest.raises(ZoomAutomationError, match="unsupported_platform"):
        worker._watch_parent()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows COM apartment")
def test_worker_starts_without_qt_and_exits_on_eof(monkeypatch, tmp_path):
    monkeypatch.delenv("SOLIN_ZOOM_PARENT_PID", raising=False)
    code = """
import sys
from unittest.mock import Mock

sys.modules["PySide6"] = None
from solin.platform.windows.zoom import native, worker
desktop = Mock()
native.WindowsDesktop = lambda: desktop
status = worker.main()
desktop.meeting.assert_not_called()
raise SystemExit(status)
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        cwd=tmp_path,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"ready": PROTOCOL_VERSION}


@pytest.fixture
def runtime(monkeypatch):
    ole = Mock()
    ole.CoInitializeEx.return_value = 0
    desktop = Mock(spec=native.WindowsDesktop)
    desktop.user = Mock()
    meeting = Mock(spec=controls.ZoomControls)
    meeting.window = native.Window(42, 7, "meeting", 100)
    hands = Mock(spec=participants.ZoomRaisedHands)
    automation = Mock()
    monkeypatch.delenv("SOLIN_ZOOM_PARENT_PID", raising=False)
    monkeypatch.setattr(
        worker,
        "ctypes",
        SimpleNamespace(
            OleDLL=lambda _: ole,
            c_void_p=ctypes.c_void_p,
            c_ulong=ctypes.c_ulong,
            c_long=ctypes.c_long,
        ),
    )
    monkeypatch.setattr(native, "WindowsDesktop", lambda: desktop)
    monkeypatch.setattr(controls, "Automation", automation)
    monkeypatch.setattr(controls, "ZoomControls", lambda *_: meeting)
    monkeypatch.setattr(participants, "ZoomRaisedHands", lambda: hands)

    def run(data: bytes, expected_exit=0):
        output = io.BytesIO()
        monkeypatch.setattr(
            worker,
            "sys",
            SimpleNamespace(
                platform="win32",
                stdin=SimpleNamespace(buffer=io.BytesIO(data)),
                stdout=SimpleNamespace(buffer=output),
                stderr=sys.stderr,
            ),
        )
        assert worker.main() == expected_exit
        ole.CoUninitialize.assert_called_once_with()
        frames = [json.loads(line) for line in output.getvalue().splitlines()]
        assert frames[0] == {"ready": PROTOCOL_VERSION}
        return frames[1:]

    return SimpleNamespace(run=run, desktop=desktop, automation=automation, meeting=meeting, hands=hands)


@pytest.mark.parametrize(
    "frame",
    [
        b"{",
        b'{"id":true,"command":"meeting"}',
        b'{"id":1,"command":"lower_hand","reference":"name"}',
        b'{"id":1,"command":"raised_hands","open_panel":1}',
        b'{"id":1,"command":"playback_microphone","muted":false,"owner":[1,true]}',
        b'{"id":1,"command":"meeting"}'.ljust(MAX_MESSAGE_BYTES),
    ],
)
def test_malformed_or_oversized_frame_stops_before_dispatch(runtime, frame):
    assert runtime.run(frame + b'\n{"id":2,"command":"meeting"}\n', expected_exit=2) == []
    runtime.desktop.meeting.assert_not_called()
    runtime.automation.assert_not_called()


def test_discovery_does_not_initialize_automation_or_touch_input(runtime):
    runtime.desktop.meeting.return_value = None
    (reply,) = runtime.run(b'{"id":1,"command":"meeting"}\n')
    assert reply["id"] == 1 and reply["connected"] is False
    runtime.automation.assert_not_called()
    runtime.desktop.cursor.assert_not_called()


def test_command_does_not_follow_a_replaced_meeting_window(runtime):
    runtime.desktop.meeting.return_value = native.Window(12, 7, "meeting", 100)
    probe, action = runtime.run(b'{"id":1,"command":"meeting"}\n{"id":2,"command":"pre_meeting"}\n')
    assert probe["connected"]
    assert action.get("error") == "meeting_not_found"
    runtime.meeting.join_audio.assert_not_called()
    runtime.desktop.cursor.assert_not_called()


def test_passive_monitor_reports_provider_errors_and_recovers(runtime):
    snapshot = RaisedHandsSnapshot(RaisedHandsStatus.READY)
    runtime.hands.snapshot.side_effect = [ZoomAutomationError("panel_closed"), OSError(), snapshot]
    replies = runtime.run(
        b"".join(
            json.dumps({"id": i, "command": "raised_hands", "open_panel": False}).encode() + b"\n"
            for i in range(1, 4)
        )
    )
    assert [reply["id"] for reply in replies] == [1, 2, 3]
    assert [reply["error"] for reply in replies[:2]] == ["panel_closed", "automation_failed"]
    assert parse_snapshot(replies[2]["snapshot"]) == snapshot
    runtime.desktop.cursor.assert_not_called()
    runtime.desktop.restore.assert_not_called()


@pytest.mark.parametrize("fail_restore", [False, True])
def test_eof_releases_playback_mute_and_reports_restore_failure(runtime, fail_restore):
    runtime.meeting.set_microphone.side_effect = [
        True,
        ZoomAutomationError("meeting_not_found") if fail_restore else True,
    ]
    (reply,) = runtime.run(
        b'{"id":1,"command":"playback_microphone","muted":true,"owner":null}\n',
        expected_exit=1 if fail_restore else 0,
    )
    assert reply["owner"] == [42, 7]
    assert runtime.meeting.set_microphone.call_args_list == [
        call(False, disconnected_ok=True),
        call(True, disconnected_ok=True),
    ]
    assert runtime.desktop.restore.call_count == 2


def test_oversized_snapshot_is_replaced_with_correlated_error(monkeypatch):
    output = io.BytesIO()
    monkeypatch.setattr(worker, "sys", SimpleNamespace(stdout=SimpleNamespace(buffer=output)))
    worker._write({"id": 2, "snapshot": "x" * MAX_MESSAGE_BYTES})
    assert json.loads(output.getvalue()) == {"id": 2, "error": "snapshot_too_large"}
