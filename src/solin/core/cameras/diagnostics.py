"""Only known capture codes may cross the process and UI boundaries."""

from enum import StrEnum


class CaptureIssue(StrEnum):
    UNAVAILABLE = "camera_unavailable"
    CREDENTIALS = "camera_credentials_unavailable"
    DECODER = "camera_decoder_unavailable"
    OBSERVATION = "camera_observation_failed"
    UPDATE = "camera_update_failed"
    MISMATCH = "camera_mode_mismatch"
    NO_FRAMES = "camera_no_frames"

    @classmethod
    def sanitize(cls, value: object) -> "CaptureIssue":
        return cls(value) if isinstance(value, str) and value in cls else cls.UNAVAILABLE


class CaptureError(RuntimeError):
    def __init__(self, issue: CaptureIssue):
        super().__init__(issue)
        self.issue = issue
