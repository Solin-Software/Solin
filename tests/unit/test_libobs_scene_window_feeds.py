from __future__ import annotations

from dataclasses import replace
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from solin.core.scenes import libobs_sidecar
from solin.core.scenes.engine import (
    REMOTE_SCENE_PREVIEWS_CHANNEL, SCENE_THUMBNAILS_CHANNEL, camera_still_channel, scene_window_channel,
)
from solin.core.scenes.ipc_protocol import SceneIpcEnvelope
from solin.core.scenes.libobs_sidecar import LibobsSidecarEngine


class _Feed:
    def __init__(self) -> None:
        self.scene_ids: tuple[str, ...] = ()
        self.configured: list[tuple] = []
        self.shutdowns = 0
        self.closing = False
        self.fail_configure = False
        self.fail_shutdown = False

    def configure(self, descriptor, scene_ids, cell_width, cell_height) -> bool:
        if self.closing:
            return False
        self.configured.append((descriptor, scene_ids, cell_width, cell_height))
        if self.fail_configure:
            raise RuntimeError("native callback removal failed during resize")
        self.scene_ids = tuple(scene_ids) if descriptor is not None else ()
        return True

    def shutdown(self) -> None:
        self.shutdowns += 1
        self.closing = True
        if self.fail_shutdown:
            raise RuntimeError("native callback removal failed during shutdown")


def _engine() -> tuple[LibobsSidecarEngine, _Feed, list[_Feed]]:
    engine = LibobsSidecarEngine()
    cards = _Feed()
    created: list[_Feed] = []

    def factory() -> _Feed:
        created.append(_Feed())
        return created[-1]

    engine._runtime_started = True
    engine._thumbnail_egress = cards  # type: ignore[assignment]
    engine._scene_render_factory = factory  # type: ignore[assignment]
    return engine, cards, created


def _request(payload: dict[str, object]) -> SceneIpcEnvelope:
    return SceneIpcEnvelope(
        message_type="set_thumbnail_egress",
        request_id="req-1",
        session_id="sess-1",
        process_generation="gen-1",
        sequence=0,
        document_revision=0,
        deadline_monotonic_ms=int(time.monotonic() * 1000) + 60_000,
        payload=payload,
    )


def _feed_payload(channel_id: str | None, scene_ids=("scene",), *, cleared: bool = False):
    payload: dict[str, object] = {
        "thumbnail_egress": None if cleared else {"transport": "shared_memory_bgra"},
        "scene_ids": [] if cleared else list(scene_ids),
        "cell_width": 0 if cleared else 640,
        "cell_height": 0 if cleared else 360,
    }
    if channel_id is not None:
        payload["channel_id"] = channel_id
    return payload


def test_each_scene_window_gets_its_own_feed_beside_the_cards() -> None:
    engine, cards, created = _engine()
    channel = scene_window_channel("pulpit")

    response = engine._handle_set_thumbnail_egress(_request(_feed_payload(channel, ("pulpit",))))
    again = engine._handle_set_thumbnail_egress(_request(_feed_payload(channel, ("pulpit",))))

    assert response.payload["applied"] and again.payload["applied"]
    assert len(created) == 1  # reconfigured in place, not duplicated
    assert created[0].scene_ids == ("pulpit",)
    assert created[0].configured[-1][2:] == (640, 360)
    assert cards.configured == []  # the card atlas is untouched
    assert engine._scene_render_feeds() == (cards, created[0])


def test_closing_a_window_drops_only_its_feed() -> None:
    engine, cards, created = _engine()
    for scene_id in ("a", "b"):
        engine._handle_set_thumbnail_egress(
            _request(_feed_payload(scene_window_channel(scene_id), (scene_id,)))
        )

    engine._handle_set_thumbnail_egress(
        _request(_feed_payload(scene_window_channel("a"), cleared=True))
    )

    assert created[0].shutdowns == 1 and created[1].shutdowns == 0
    assert engine._scene_render_feeds() == (cards, created[1])


def test_requests_without_a_channel_still_address_the_card_atlas() -> None:
    engine, cards, created = _engine()

    engine._handle_set_thumbnail_egress(_request(_feed_payload(None, ("a", "b"))))
    engine._handle_set_thumbnail_egress(_request(_feed_payload(SCENE_THUMBNAILS_CHANNEL, cleared=True)))

    assert [call[1] for call in cards.configured] == [("a", "b"), ()]
    assert cards.shutdowns == 0  # the atlas outlives a closed panel
    assert created == []


def test_expired_remote_atlas_attach_cannot_replace_the_feed_and_detach_still_runs() -> None:
    engine, cards, _ = _engine()
    feed = _Feed()
    factory = Mock(return_value=feed)
    engine._remote_preview_factory = factory
    channel = REMOTE_SCENE_PREVIEWS_CHANNEL
    payload = _feed_payload(channel, ("visible",))
    payload.update(
        cell_width=256, cell_height=144,
        thumbnail_egress={"channel_id": channel, "generation": 1, "width": 256, "height": 144},
    )
    request = _request(payload)
    assert engine._handle_set_thumbnail_egress(request).payload["applied"]
    expired = replace(request, deadline_monotonic_ms=1, payload={**payload, "scene_ids": ["obsolete"]})
    assert engine._handle_set_thumbnail_egress(expired).payload["error_code"] == "deadline_exceeded"
    assert feed.scene_ids == ("visible",)
    assert len(feed.configured) == 1

    detach = replace(expired, payload=_feed_payload(channel, cleared=True))
    assert engine._handle_set_thumbnail_egress(detach).payload["applied"]
    assert engine._scene_render_feeds() == (cards,)


@pytest.mark.parametrize("channel", ["program", "scene-window:", "scene-window:\n", 42])
def test_unknown_channels_are_refused(channel) -> None:
    engine, cards, created = _engine()

    response = engine._handle_set_thumbnail_egress(_request(_feed_payload(channel)))

    assert not response.payload["applied"]
    assert cards.configured == [] and created == []


def test_clearing_a_window_that_never_opened_creates_nothing() -> None:
    engine, _cards, created = _engine()

    response = engine._handle_set_thumbnail_egress(
        _request(_feed_payload(scene_window_channel("never"), cleared=True))
    )

    assert response.payload["applied"]
    assert created == []


def test_scene_window_feeds_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(libobs_sidecar, "_MAXIMUM_SCENE_WINDOW_FEEDS", 2)
    engine, _cards, created = _engine()

    results = [
        engine._handle_set_thumbnail_egress(
            _request(_feed_payload(scene_window_channel(str(index)), (str(index),)))
        ).payload["applied"]
        for index in range(3)
    ]

    assert results == [True, True, False]
    assert len(created) == 2


def test_feed_attachment_failure_is_rejected_and_frees_capacity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(libobs_sidecar, "_MAXIMUM_SCENE_WINDOW_FEEDS", 1)
    engine, cards, created = _engine()
    configure = _Feed.configure

    def configure_if_available(self, descriptor, scene_ids, cell_width, cell_height):
        if scene_ids == ("unavailable",):
            return False
        return configure(self, descriptor, scene_ids, cell_width, cell_height)

    monkeypatch.setattr(_Feed, "configure", configure_if_available)
    failed = engine._handle_set_thumbnail_egress(
        _request(_feed_payload(scene_window_channel("unavailable"), ("unavailable",)))
    )
    assert not failed.payload["applied"]
    assert engine._scene_render_feeds() == (cards,)
    assert created[0].shutdowns == 1

    attached = engine._handle_set_thumbnail_egress(_request(_feed_payload(scene_window_channel("available"))))
    assert attached.payload["applied"]


@pytest.mark.parametrize("cleared", [True, False], ids=["close", "resize-rollback"])
def test_feed_with_failed_detach_keeps_capacity_until_reopen_can_close_it(monkeypatch, cleared):
    monkeypatch.setattr(libobs_sidecar, "_MAXIMUM_SCENE_WINDOW_FEEDS", 1)
    engine, cards, created = _engine()
    channel = scene_window_channel("a")
    opened = engine.handle(_request(_feed_payload(channel)))
    assert opened.payload["applied"]
    original = created[0]
    original.fail_configure = not cleared
    original.fail_shutdown = True

    failed = engine.handle(_request(_feed_payload(channel, ("resized",), cleared=cleared)))
    assert not failed.payload["applied"]
    assert engine._scene_render_feeds() == (cards, original)

    other_channel = engine.handle(_request(_feed_payload(scene_window_channel("b"))))
    assert not other_channel.payload["applied"]
    assert other_channel.payload["error_code"] == "thumbnail_egress_failed"
    reopened = engine.handle(_request(_feed_payload(channel)))
    assert not reopened.payload["applied"]
    assert reopened.payload["error_code"] == "thumbnail_feed_closing"
    assert created == [original]

    original.fail_shutdown = False
    assert engine.handle(_request(_feed_payload(channel))).payload["applied"]
    assert len(created) == 2
    assert engine._scene_render_feeds() == (cards, created[1])


def test_shutdown_releases_every_scene_window_feed() -> None:
    engine, _cards, created = _engine()
    engine._handle_set_thumbnail_egress(
        _request(_feed_payload(scene_window_channel("a"), ("a",)))
    )

    engine.shutdown()

    assert created[0].shutdowns == 1
    assert engine._scene_window_feeds == {}


def test_control_loop_retries_a_failed_window_detach_without_reopening(monkeypatch):
    engine, _cards, created = _engine()
    channel = scene_window_channel("a")
    now = 100.0
    monkeypatch.setattr(libobs_sidecar, "time", SimpleNamespace(monotonic=lambda: now))
    assert engine.handle(_request(_feed_payload(channel))).payload["applied"]
    feed = created[0]
    feed.fail_shutdown = True
    assert not engine.handle(_request(_feed_payload(channel, cleared=True))).payload["applied"]
    attempts = feed.shutdowns

    engine.poll_outputs()
    assert feed.shutdowns == attempts
    now += 2.0
    engine.poll_outputs()
    assert feed.shutdowns == attempts + 1
    assert channel in engine._scene_window_feeds
    feed.fail_shutdown = False
    now += 2.0
    engine.poll_outputs()
    assert channel not in engine._scene_window_feeds


class _Graph:
    def __init__(self, cameras=("stage",)) -> None:
        self.cameras = set(cameras)
        self.prepared: list[str] = []
        self.released: list[str] = []

    def prepare_camera_still(self, camera_id: str) -> bool:
        self.prepared.append(camera_id)
        return camera_id in self.cameras

    def release_camera_still(self, camera_id: str) -> None:
        self.released.append(camera_id)


def _still_engine(graph: _Graph):
    engine, cards, scene_feeds = _engine()
    stills: list[_Feed] = []

    def factory() -> _Feed:
        stills.append(_Feed())
        return stills[-1]

    engine._camera_still_factory = factory  # type: ignore[assignment]
    engine._scene_graph = graph  # type: ignore[assignment]
    return engine, scene_feeds, stills


def test_a_camera_still_feed_builds_its_still_first_and_releases_it_after() -> None:
    graph = _Graph()
    engine, scene_feeds, stills = _still_engine(graph)
    channel = camera_still_channel("stage")

    opened = engine._handle_set_thumbnail_egress(_request(_feed_payload(channel, ("stage",))))
    assert opened.payload["applied"]
    assert graph.prepared == ["stage"] and len(stills) == 1 and scene_feeds == []
    assert stills[0].scene_ids == ("stage",)

    engine._handle_set_thumbnail_egress(_request(_feed_payload(channel, cleared=True)))
    assert stills[0].shutdowns == 1 and graph.released == ["stage"]


def test_a_camera_no_scene_shows_cannot_be_pictured() -> None:
    engine, _scene_feeds, stills = _still_engine(_Graph(cameras=()))

    response = engine._handle_set_thumbnail_egress(
        _request(_feed_payload(camera_still_channel("ghost"), ("ghost",)))
    )

    assert not response.payload["applied"]
    assert response.payload["error_code"] == "camera_unavailable"
    assert stills == []


def test_camera_still_rejected_at_capacity_never_borrows_a_graph_source(monkeypatch):
    monkeypatch.setattr(libobs_sidecar, "_MAXIMUM_SCENE_WINDOW_FEEDS", 1)
    graph = _Graph()
    engine, _, stills = _still_engine(graph)
    assert engine.handle(_request(_feed_payload(scene_window_channel("a")))).payload["applied"]

    denied = engine.handle(_request(_feed_payload(camera_still_channel("stage"), ("stage",))))

    assert not denied.payload["applied"]
    assert not stills and not graph.prepared and not graph.released


def test_failed_still_detach_preserves_graph_ownership_until_shutdown_retry():
    graph = _Graph()
    graph.shutdown = Mock()
    engine, _, stills = _still_engine(graph)
    engine._runtime = runtime = Mock()
    channel = camera_still_channel("stage")
    assert engine.handle(_request(_feed_payload(channel, ("stage",)))).payload["applied"]
    stills[0].fail_shutdown = True

    failed = engine.handle(_request(_feed_payload(channel, cleared=True)))
    assert not failed.payload["applied"]
    assert not graph.released
    engine._prepare_camera_stills()
    assert graph.prepared == ["stage"]

    engine.shutdown()
    assert not graph.released
    graph.shutdown.assert_not_called()
    runtime.shutdown.assert_not_called()

    stills[0].fail_shutdown = False
    engine.shutdown()
    assert graph.released == ["stage"]
    graph.shutdown.assert_called_once_with()
    runtime.shutdown.assert_called_once_with()


def test_camera_stills_are_rebuilt_after_the_graph_is() -> None:
    from solin.core.scenes.engine import camera_still_channel

    graph = _Graph(cameras=("stage", "audience"))
    engine, _scene_feeds, _stills = _still_engine(graph)
    for camera in ("stage", "audience"):
        engine._handle_set_thumbnail_egress(
            _request(_feed_payload(camera_still_channel(camera), (camera,)))
        )
    engine._handle_set_thumbnail_egress(
        _request(_feed_payload(scene_window_channel("pulpit"), ("pulpit",)))
    )
    graph.prepared.clear()

    engine._prepare_camera_stills()

    assert sorted(graph.prepared) == ["audience", "stage"]  # scene windows need none
