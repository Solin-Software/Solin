import pytest

from solin.features.zoom.sequences import run_sequence
from solin.features.zoom.state import StepFailure, ZoomAutomationError


class Controls:
    def __init__(self, failures=None):
        self.calls = []
        self.failures = failures or {}

    def begin_step(self):
        pass

    def check_meeting(self):
        if self.failures.get("meeting"):
            raise ZoomAutomationError("meeting_not_found")

    def _call(self, name, *args):
        self.calls.append((name, *args))
        if name in self.failures:
            raise ZoomAutomationError(self.failures[name])

    def join_audio(self):
        self._call("join")

    def leave_audio(self):
        self._call("leave")

    def set_microphone(self, enabled):
        self._call("microphone", enabled)
        return True

    def set_video(self, enabled):
        self._call("video", enabled)

    def mute_all(self, allow_unmute):
        self._call("mute_all", allow_unmute)

    def ask_all_to_unmute(self):
        self._call("ask_all")


@pytest.mark.parametrize(
    ("sequence", "calls"),
    [
        ("pre_meeting", [("join",), ("microphone", True), ("video", True), ("mute_all", False)]),
        ("post_meeting", [("leave",), ("video", False), ("mute_all", True), ("ask_all",)]),
    ],
)
def test_sequences_preserve_order_and_permission_semantics(sequence, calls):
    controls = Controls()
    progress = []
    result = run_sequence(controls, sequence, progress.append)
    assert result.ok
    assert controls.calls == calls
    assert len(progress) == 4


def test_failure_does_not_skip_independent_safety_steps():
    controls = Controls({"video": "camera_unavailable"})
    result = run_sequence(controls, "pre_meeting")
    assert result.failed_steps == (StepFailure("video_on", "camera_unavailable"),)
    assert controls.calls[-1] == ("mute_all", False)


def test_meeting_loss_stops_the_sequence():
    controls = Controls({"meeting": True})
    result = run_sequence(controls, "pre_meeting")
    assert result.failed_steps[0].code == "meeting_not_found"
    assert controls.calls == []


def test_invalid_sequence_does_not_touch_controls():
    controls = Controls()
    with pytest.raises(ValueError):
        run_sequence(controls, "start_share")
    assert controls.calls == []
