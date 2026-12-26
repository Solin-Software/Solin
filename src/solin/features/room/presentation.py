"""Meeting invitations and device discovery. No subprocess work on the GUI thread."""

import json
import subprocess
import sys
from dataclasses import replace
from datetime import datetime
from typing import Any

from solin.core.hosted_meeting.links import LinkMode
from solin.core.hosted_meeting.settings import MeetingQuality, RoomSettings
from solin.core.hub.binaries import find_bridge, helper_environment
from solin.core.media.recording import explicit_device


def playback_devices() -> list[dict[str, str]]:
    bridge = find_bridge()
    if bridge is None:
        return []
    result = subprocess.run(
        [str(bridge), "devices"],
        timeout=5,
        capture_output=True,
        env=helper_environment(),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0,
        check=True,
    )
    return [
        dict(id=str(row["id"]), name=str(row.get("name") or row["id"]))
        for row in json.loads(result.stdout)
        if row.get("id")
    ]


def form_values(s: RoomSettings) -> dict[str, Any]:
    return dict(
        enabled=s.enabled,
        name=s.hall_name,
        quality=s.quality.value,
        mode=s.link_mode.value,
        feed=s.hall_feed_mode,
        input=s.hall_feed_id,
        inputName=s.hall_feed_name,
        level=s.hall_level,
        delay=s.hall_feed_delay_ms,
        echo=s.echo_cancellation,
        output=s.remote_audio_id,
        outputName=s.remote_audio_name,
        port=s.web_port,
    )


def edited(s: RoomSettings, form: dict) -> RoomSettings:
    named = form["feed"] == "device"
    if named and not explicit_device(form["input"]):
        raise ValueError("Invalid hall input")
    return replace(
        s,
        enabled=form["enabled"],
        hall_name=" ".join(form["name"].split())[:80],
        quality=MeetingQuality(form["quality"]),
        link_mode=LinkMode(form["mode"]),
        hall_feed_mode=form["feed"],
        hall_feed_id=form["input"] if named else "",
        hall_feed_name=form["inputName"] if named else "",
        hall_feed_delay_ms=form["delay"],
        hall_level=form["level"],
        echo_cancellation=form["echo"],
        remote_audio_id=form["output"],
        remote_audio_name=form["outputName"] if form["output"] else "",
        web_port=form["port"],
    )


def meeting_time(date: str, time: str) -> datetime | None:
    try:
        when = datetime.fromisoformat(f"{date}T{time}")
        if when.tzinfo or when.second or when.microsecond:
            return None
        result = when.astimezone()
        return result if datetime.fromtimestamp(result.timestamp()) == when else None
    except (ValueError, OverflowError, OSError):
        return None
