"""Solin's side of the hosted meeting's remote-control page (/r): MeetingRemoteControl over
the same adapters as the local-network remote, limited to what the page offers."""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication

from solin.controllers.meeting_remote_control import OWNER, MeetingRemoteControl
from solin.core.remote_control.media.contracts import (
    CatalogCollection,
    CatalogKind,
    RemoteMeetingType,
)
from tests.unit.test_remote_control_controller import _controller

_APP = QCoreApplication.instance() or QCoreApplication([])
WEEK = date(2026, 12, 14)


def _run(coro: Any, timeout: float = 5.0) -> Any:
    """Run ``coro`` on its own loop thread (as the meeting does) while Qt runs here."""

    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            box["error"] = exc

    thread = threading.Thread(target=target)
    thread.start()
    deadline = time.monotonic() + timeout
    while thread.is_alive() and time.monotonic() < deadline:
        _APP.processEvents()
        time.sleep(0.005)
    thread.join(0.1)
    assert not thread.is_alive(), "the command never finished"
    if "error" in box:
        raise box["error"]
    return box["value"]


@pytest.fixture
def host(tmp_path: Path):
    media_path = tmp_path / "opening.mp4"
    media_path.write_bytes(b"media")
    playlist = {"id": "playlist-1", "name": "Program",
                "items": [{"id": "media-1", "title": "Opening", "type": "video", "url": str(media_path)}]}
    controller, _session, _playback, _media, projection = _controller(tmp_path, [playlist])
    backends = controller._backends
    backends.media.refresh_catalog_synchronously()
    remote = MeetingRemoteControl(backends, meeting_week_start=lambda: WEEK)
    remote.projection = projection  # type: ignore[attr-defined]
    remote.controller = controller  # type: ignore[attr-defined]
    yield remote
    remote.stop()
    controller.stop()


def _play(remote: MeetingRemoteControl, source: str = "playlist", collection: str = "playlist-1",
          node: str = "media-1", command_id: str | None = None) -> dict[str, Any]:
    revision = remote.view()["media"]["catalogRevision"]
    return {"commandId": command_id or str(uuid.uuid4()), "type": "play",
            "origin": {"source": source, "collectionId": collection, "nodeId": node},
            "catalogRevision": revision, "startPaused": False}


def test_nothing_is_shown_or_done_until_a_meeting_runs(host):
    assert host.view() == {"media": None, "scenes": None, "timer": None}
    result = _run(host.command("media", {"commandId": str(uuid.uuid4()), "type": "stop"}))
    assert result["ok"] is False and result["error"]["code"] == "unavailable"


def test_the_view_has_media_timer_and_no_volatile_fields(host):
    host.set_active(True, "midweek")
    view = host.view()
    media = view["media"]
    assert media["ready"] is True
    assert [c["id"] for c in media["collections"]] == ["playlist-1"]
    assert set(media["playback"]) == {"state", "sessionId", "title", "mediaKind", "origin",
                                      "canPause", "canResume", "canStop"}
    timer = view["timer"]
    assert {"scheduleRevision", "parts", "live"} <= set(timer)
    assert {"elapsedSeconds", "epochMs", "state", "partId"} <= set(timer["live"])
    assert view["scenes"] is None  # this Solin has no scenes


def test_play_from_a_playlist_reaches_the_projection(host):
    host.set_active(True, "midweek")
    result = _run(host.command("media", _play(host)))
    assert result == {"ok": True, "error": None}
    assert host.projection.projected is not None
    queue, _index = host.projection.projected
    assert queue[0]["origin_kind"] == "playlist"


def test_the_same_command_twice_runs_once(host):
    host.set_active(True, "midweek")
    command = _play(host)
    assert _run(host.command("media", command))["ok"] is True
    host.projection.projected = None
    assert _run(host.command("media", command))["ok"] is True
    assert host.projection.projected is None


def test_commands_the_page_does_not_offer_are_refused(host):
    host.set_active(True, "midweek")
    seek = {"commandId": str(uuid.uuid4()), "type": "seek", "playbackSessionId": str(uuid.uuid4()),
            "positionMs": 1000}
    volume = {"commandId": str(uuid.uuid4()), "type": "set_volume", "volume": 10}
    folder = _play(host, source="linked_folder", collection="watched", node="x")
    other_week = _play(host, source="meeting", collection="meeting-other", node="x")
    reset_all = {"commandId": str(uuid.uuid4()), "type": "reset_all", "scheduleRevision": 1}
    for family, payload in (("media", seek), ("media", volume), ("media", folder), ("media", other_week),
                            ("timer", reset_all)):
        result = _run(host.command(family, payload))
        assert result["ok"] is False
        assert result["error"]["code"] in {"forbidden", "invalid"}, (family, payload, result)
    assert host.projection.projected is None


def test_malformed_commands_are_invalid(host):
    host.set_active(True, "midweek")
    for family, payload in (("media", {"type": "play"}), ("timer", {"commandId": "x", "type": "nope"}),
                            ("lights", {"commandId": str(uuid.uuid4()), "type": "on"}),
                            ("scenes", {"commandId": str(uuid.uuid4())})):
        result = _run(host.command(family, payload))
        assert result["ok"] is False and result["error"]["code"] in {"invalid", "unavailable"}


def test_a_stale_timer_schedule_is_reported(host):
    host.set_active(True, "midweek")
    revision = host.view()["timer"]["scheduleRevision"]
    start = {"commandId": str(uuid.uuid4()), "type": "start_part", "scheduleRevision": revision + 7,
             "partId": "part-1"}
    result = _run(host.command("timer", start))
    assert result["ok"] is False
    assert result["error"]["code"] in {"schedule_stale", "not_found", "blocked", "unavailable"}


def test_only_this_weeks_meeting_and_its_type_are_offered(host):
    host.set_active(True, "weekend")
    collections = [
        CatalogCollection("mw", CatalogKind.MEETING, "Midweek", week_start=WEEK,
                          meeting_type=RemoteMeetingType.MIDWEEK),
        CatalogCollection("we", CatalogKind.MEETING, "Weekend", week_start=WEEK,
                          meeting_type=RemoteMeetingType.WEEKEND),
        CatalogCollection("old", CatalogKind.MEETING, "Last week", week_start=date(2026, 12, 7),
                          meeting_type=RemoteMeetingType.WEEKEND),
        CatalogCollection("folder", CatalogKind.LINKED_FOLDER, "Folder"),
        CatalogCollection("pl", CatalogKind.PLAYLIST, "Songs"),
    ]
    assert [c.id for c in host._meeting_collections(collections)] == ["we", "pl"]
    # A meeting of another kind (special, unscheduled) sees the whole week.
    host.set_active(True, "unscheduled")
    assert [c.id for c in host._meeting_collections(collections)] == ["mw", "we", "pl"]


def test_listeners_hear_changes_and_can_leave(host):
    calls: list[int] = []
    unsubscribe = host.subscribe(lambda: calls.append(1))
    host.set_active(True, "midweek")
    assert calls
    unsubscribe()
    calls.clear()
    host.set_active(False)
    assert calls == []


def test_the_meeting_keeps_the_adapters_on_while_the_local_remote_is_off(host):
    backends = host.controller._backends
    host.set_active(True, "midweek")
    assert backends._needs[OWNER] == (True, True)
    assert backends.used_by_others("local-network")
    host.set_active(False)
    assert OWNER not in backends._needs
    assert not backends.used_by_others("local-network")


def _first_media(view: dict) -> tuple[str, dict]:
    collection = view["media"]["collections"][0]
    return collection["id"], collection["nodes"][0]


def test_thumbnails_are_small_and_only_for_items_on_the_page(host):
    import base64
    import io

    from PIL import Image

    from solin.controllers.meeting_remote_control import THUMBNAIL_SIZE

    host.set_active(True, "midweek")
    collection_id, node = _first_media(host.view())
    assert node["mediaKind"] == "video" and node["thumbnailId"]
    good = {"collectionId": collection_id, "nodeId": node["id"], "thumbnailId": node["thumbnailId"]}
    stale = {**good, "thumbnailId": "an-older-picture"}
    elsewhere = {"collectionId": "watched", "nodeId": node["id"], "thumbnailId": node["thumbnailId"]}
    result = _run(host.thumbnails([good, stale, elsewhere, "junk"]))
    assert list(result) == [node["thumbnailId"]]
    url = result[node["thumbnailId"]]
    assert url.startswith("data:image/jpeg;base64,")
    image = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))
    assert image.width <= THUMBNAIL_SIZE[0] and image.height <= THUMBNAIL_SIZE[1]
    assert len(url) < 8000


def test_no_thumbnails_without_a_meeting(host):
    collection_id, node = "playlist-1", {"id": "media-1", "thumbnailId": "x"}
    assert _run(host.thumbnails([{"collectionId": collection_id, "nodeId": node["id"],
                                  "thumbnailId": node["thumbnailId"]}])) == {}


def test_scene_cards_choose_the_virtual_cameras_scene_only(tmp_path):
    """As in Solin's scenes strip: /r picks the virtual camera's scene; the projection stays Solin's."""

    from types import SimpleNamespace

    from PySide6.QtCore import QObject, Signal

    from solin.core.remote_control.media.scenes import (
        RemoteScenesSnapshot,
        RemoteScenesState,
        SceneOutputSnapshot,
        SceneRecordingSnapshot,
        VirtualCameraSnapshot,
    )

    output = SceneOutputSnapshot("s1", "s1", True)
    context = str(uuid.uuid4())
    state = RemoteScenesState(RemoteScenesSnapshot(
        context_id=context, revision=0, engine_status="ready", preview_enabled=False,
        scenes=(("s1", "Stage"), ("s2", "Wide")), projection=output,
        virtual_camera=VirtualCameraSnapshot(output, True, "ok", True),
        recording=SceneRecordingSnapshot("idle", True, True, False, None, None),
    ))
    executed: list = []

    async def execute(command, authorized):
        executed.append(command)
        return None

    class _Scenes(QObject):
        snapshot_updated = Signal()

        def set_active(self, active: bool) -> None:
            self.active = active

        def abort_pending_commands(self) -> None:
            pass

    scenes = _Scenes()
    scenes.operations = SimpleNamespace(state=state, execute=execute, previews=None)
    controller, *_ = _controller(tmp_path, [])
    backends = controller._backends
    backends._scenes = scenes
    remote = MeetingRemoteControl(backends, meeting_week_start=lambda: WEEK)
    try:
        remote.set_active(True, "midweek")

        def select(output: str) -> dict:
            return {"commandId": str(uuid.uuid4()), "contextId": context, "revision": 0,
                    "type": "select_scene", "sceneId": "s2", "output": output}

        refused = _run(remote.command("scenes", select("projection")))
        assert refused["ok"] is False and refused["error"]["code"] == "forbidden"
        assert executed == []
        assert _run(remote.command("scenes", select("virtual_camera")))["ok"] is True
        assert [c.output.value for c in executed] == ["virtual_camera"]
    finally:
        backends._scenes = None
        remote.stop()
        controller.stop()
