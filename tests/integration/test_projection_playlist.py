import sys
from types import SimpleNamespace
from unittest.mock import Mock
import uuid

import pytest
from PySide6.QtCore import QDateTime, QObject, QPoint, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from solin.controllers.playback_protection_controller import PlaybackProtectionController
from solin.controllers.projection_playback_operations import ProjectionPlaybackOperations
from solin.core.foundation.constants import ORDER_NEXT, ORDER_OFF, ORDER_RANDOM
from solin.core.foundation.runtime_paths import ProfilePaths
from solin.core.foundation.settings_store import SettingsStore
from solin.core.media.destinations import MediaDestinationRequest
from solin.core.media.playback_state import SolinPlaybackState
from solin.core.media.profile_store import ProfileMediaStore
from solin.core.media.settings import MediaSettingsStore, ProjectionPlaybackSettingsStore
from solin.core.projection.image_framing import IDENTITY_IMAGE_TRANSFORM, ImageTransform
from solin.core.timer.models import MediaCountdownPresentation
from solin.ui.incremental_load import IncrementalLoadState
from solin.widgets.playlist.panel import PlaylistPanel
import solin.widgets.projection.bar as projection_bar
from solin.widgets.projection.audio import ProjectionAudioMixin
from solin.widgets.projection.playlist import ProjectionPlaylistMixin
from tests._qt import wait_for_cocoa_minimization, wait_until


class _Signal:
    def __init__(self):
        self.emissions = []

    def emit(self, *args):
        self.emissions.append(args)


class _Panel:
    def is_open(self):
        return False


class _Timer:
    def stop(self):
        pass


class _ThumbnailQueue(QObject):
    info_ready = Signal(int, QPixmap, str)

    def clear(self):
        pass


class _PlaybackSettings:
    def playback_order(self):
        return "off"


class _Media(QObject):
    volume_changed = Signal(float)
    state_changed = Signal(object)
    duration_changed = Signal(int)
    position_changed = Signal(int)
    media_ended = Signal()
    playback_source_changed = Signal(bool)
    buffer_progress = Signal(int, int)
    playback_recovery_changed = Signal(bool)

    is_playing = False
    volume = 0.5
    playback_rate = 1.0

    def set_playback_rate(self, rate):
        self.playback_rate = rate

    def set_volume(self, volume):
        self.volume = volume
        self.volume_changed.emit(volume)

    def set_playing(self, playing):
        self.is_playing = playing
        self.state_changed.emit(
            SolinPlaybackState.PLAYING if playing else SolinPlaybackState.PAUSED
        )


@pytest.fixture
def projection_controls(tmp_path, monkeypatch):
    settings = SettingsStore.for_namespace(f"projection-lifecycle-{uuid.uuid4().hex}", "test")
    media = _Media()
    protection = PlaybackProtectionController(MediaSettingsStore(settings), media)
    playback = ProjectionPlaybackOperations(media, ProjectionPlaybackSettingsStore(settings), protection)
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *error: errors.append(error))
    bar = None
    try:
        bar = projection_bar.ProjectionBar(
            media,
            playback_settings=ProjectionPlaybackSettingsStore(settings),
            playback=playback,
            profile_paths=Mock(spec=ProfilePaths),
            profile_media_store=Mock(spec=ProfileMediaStore),
            media_cache_dir=tmp_path,
            media_info_queue_factory=_ThumbnailQueue,
        )
        yield SimpleNamespace(bar=bar, media=media, protection=protection, playback=playback, errors=errors)
    finally:
        if bar is not None:
            bar.overlay_preparation_handle.cancel()
            bar.close()
            bar.deleteLater()
        protection.deleteLater()
        media.deleteLater()
        settings.clear()


@pytest.fixture(params=["standalone", "child"])
def countdown_window(projection_controls, request):
    bar = projection_controls.bar
    window = bar
    if request.param == "child":
        window = QWidget()
        request.addfinalizer(window.deleteLater)
        request.addfinalizer(window.close)
        container = QWidget(window)
        QHBoxLayout(container).addWidget(bar)
        QHBoxLayout(window).addWidget(container)
    window.show()
    wait_for_cocoa_minimization(window, minimized=False)
    return window


def _set_minimized(window: QWidget, *, minimized: bool) -> None:
    if minimized:
        window.showMinimized()
    else:
        window.showNormal()
    # Process spontaneous show/hide events even when Qt reports the requested state immediately.
    wait_until(
        lambda: window.isMinimized() == minimized,
        description=f"countdown window minimized={minimized}",
    )
    wait_for_cocoa_minimization(window, minimized=minimized)


def test_countdown_restores_latest_value_and_color_without_another_tick(
    projection_controls, countdown_window,
):
    bar = projection_controls.bar
    target = QDateTime.currentDateTime().addSecs(30)
    bar.activate_timer(target, MediaCountdownPresentation.CIRCULAR, remaining=30, total=30)
    label = bar.timer_countdown_label
    normal = label.styleSheet()
    _set_minimized(countdown_window, minimized=True)
    bar.update_timer(1, 30)
    bar.update_timer(0, 30)
    bar.set_timer_blink(True)
    assert label.text() == "00:30"
    assert label.styleSheet() == normal

    _set_minimized(countdown_window, minimized=False)
    assert label.text() == "00:00"
    assert label.styleSheet() != normal

    bar.activate_timer(target, MediaCountdownPresentation.YEARLY_TEXT, remaining=30, total=30)
    assert label.styleSheet() == normal
    assert label.isVisible()
    assert bar.close_btn.isVisible()
    assert not bar.play_btn.isVisible()
    stopped = QSignalSpy(bar.stop_requested)
    bar.close_btn.click()
    assert stopped.count() == 1
    assert not projection_controls.errors


def test_preview_unsubscribe_preserves_pending_countdown_color(
    projection_controls, countdown_window, request,
):
    bar = projection_controls.bar
    unsubscribe = bar.observe_video_output(Mock(), visibility=True)
    request.addfinalizer(unsubscribe)
    bar.activate_timer(
        QDateTime.currentDateTime(), MediaCountdownPresentation.CIRCULAR, remaining=0, total=30,
    )
    label = bar.timer_countdown_label
    normal = label.styleSheet()
    bar.set_timer_blink(True)
    assert label.styleSheet() != normal

    _set_minimized(countdown_window, minimized=True)
    unsubscribe()
    bar.set_timer_blink(False)
    assert label.styleSheet() != normal

    _set_minimized(countdown_window, minimized=False)
    assert label.styleSheet() == normal
    assert not projection_controls.errors


@pytest.mark.parametrize("kind", ["browser", *MediaCountdownPresentation])
def test_expanded_projection_requests_native_output(projection_controls, kind):
    bar = projection_controls.bar
    if kind == "browser":
        bar.activate_browser_tab("Browser tab")
    else:
        bar.activate_timer(QDateTime.currentDateTime().addSecs(90), kind, remaining=90, total=90)
    assert not bar.native_video_output_requested

    bar._expand()
    assert bar.native_video_output_requested
    unavailable = bar.video_preview.findChild(QLabel, "NativePreviewUnavailable")
    assert unavailable is not None and not unavailable.isHidden()
    bar.set_native_video_output_active(True)
    assert bar.native_video_output_surface is not None
    assert unavailable.isHidden()
    bar.set_native_video_output_active(False)
    assert not unavailable.isHidden()

    bar._collapse()
    assert not bar.native_video_output_requested


def test_image_editor_retains_framing_without_a_native_output(projection_controls, tmp_path):
    bar = projection_controls.bar
    image = QPixmap(320, 180)
    image.fill(QColor("white"))
    path = tmp_path / "preview.png"
    assert image.save(str(path))
    bar.activate_image("Image", path.read_bytes(), persist_operator_copy=False)
    bar._expand()
    framing = bar.preview_content.set_current_transform(ImageTransform(2.0, 0.2, -0.1))
    assert framing.zoom == 2.0
    assert not bar.native_video_output_requested

    bar._collapse()
    bar._expand()
    assert bar.preview_content.current_transform() == framing
    assert not bar.native_video_output_requested


@pytest.mark.parametrize("initial_enabled", [False, True])
@pytest.mark.parametrize("item_count", [0, 3])
@pytest.mark.parametrize("completed_units", range(3))
def test_protection_changes_preserve_deferred_overlay(
    projection_controls, initial_enabled, item_count, completed_units,
):
    controls = projection_controls
    bar = controls.bar
    handle = bar.overlay_preparation_handle
    if completed_units:
        handle.start()
        for _ in range(completed_units):
            handle._run_next_unit()
    overlay = bar.overlay
    state = handle.state
    controls.playback.commit_queue(controls.playback.new_queue(
        [{"title": str(index)} for index in range(item_count)], index=max(0, item_count - 2),
    ))

    controls.protection.set_enabled(initial_enabled)
    controls.protection.set_enabled(not initial_enabled)
    controls.media.set_playing(True)
    assert bar.seek_slider.isEnabled() is initial_enabled
    if item_count > 1:
        assert not bar.prev_btn.isHidden()
        assert not bar.next_btn.isHidden()
        assert bar.prev_btn.isEnabled() is initial_enabled
        assert bar.next_btn.isEnabled() is initial_enabled
    controls.protection.set_enabled(initial_enabled)
    assert bar.seek_slider.isEnabled() is not initial_enabled
    if item_count > 1:
        assert bar.prev_btn.isEnabled() is not initial_enabled
        assert bar.next_btn.isEnabled() is not initial_enabled
    controls.media.set_playing(False)

    assert controls.errors == []
    assert bar.seek_slider.isEnabled()
    assert bar.overlay is overlay
    assert not bar._overlay_ready
    assert handle.state is state


@pytest.mark.parametrize("item_count", [0, 1, 3])
@pytest.mark.parametrize("from_saved_playlist", [False, True])
@pytest.mark.parametrize("locked", [False, True])
def test_overlay_completion_and_protection_changes_sync_current_navigation(
    projection_controls, item_count, from_saved_playlist, locked,
):
    controls = projection_controls
    bar = controls.bar
    controls.protection.set_enabled(True)
    controls.media.set_playing(locked)
    controls.playback.commit_queue(controls.playback.new_queue(
        [{"title": str(index)} for index in range(item_count)],
        index=max(0, item_count - 2), from_saved_playlist=from_saved_playlist,
    ))

    bar._ensure_overlay_ready()

    assert bar.overlay_preparation_handle.state is IncrementalLoadState.READY
    assert bar._overlay_ready
    show = item_count > 1
    assert bar.prev_btn.isHidden() is not show
    assert bar.next_btn.isHidden() is not show
    assert bar.ov_panel_btn.isHidden() is not show
    assert bar.ov_send_temp_btn.isHidden() is not (show and not from_saved_playlist)
    if show:
        assert bar.prev_btn.isEnabled() is not locked
        assert bar.next_btn.isEnabled() is not locked
        controls.media.set_playing(not locked)
        assert bar.prev_btn.isEnabled() is locked
        assert bar.next_btn.isEnabled() is locked
    assert controls.errors == []


def test_projection_bar_uses_playlist_mixin():
    assert projection_bar.ProjectionPlaylistMixin is ProjectionPlaylistMixin
    assert issubclass(projection_bar.ProjectionBar, ProjectionPlaylistMixin)
    assert (
        projection_bar.ProjectionBar._toggle_playlist_panel
        is ProjectionPlaylistMixin._toggle_playlist_panel
    )
    assert (
        projection_bar.ProjectionBar._resolve_idle_path
        is ProjectionPlaylistMixin._resolve_idle_path
    )


@pytest.mark.parametrize("option", ["aspect", "bounds"])
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize(
    ("draft", "constrained"),
    [
        (IDENTITY_IMAGE_TRANSFORM, IDENTITY_IMAGE_TRANSFORM),
        (ImageTransform(2.0, 1.5, -1.5), ImageTransform(2.0, 0.5, -0.5)),
        (ImageTransform(0.5, 0.2, -0.2), ImageTransform(0.5, 0.0, 0.0)),
    ],
    ids=["identity", "out-of-bounds-pan", "zoomed-out"],
)
def test_image_framing_options_only_update_preview_until_apply(
    projection_controls, option, enabled, draft, constrained,
):
    bar = projection_controls.bar
    bar._ensure_overlay_ready()
    preview = bar.preview_content
    preview.resize(1600, 900)
    preview.set_image_mode(True)
    pixmap = QPixmap(1600, 900)
    pixmap.fill(QColor("white"))
    preview.set_image_pixmap_fresh(pixmap)
    bar._on_image_match_projection_aspect_changed(not enabled if option == "aspect" else True)
    bar._on_image_constrain_to_frame_changed(not enabled if option == "bounds" else True)
    previous = preview.set_current_transform(draft)
    applied = QSignalSpy(bar.image_apply_transform)
    applied_instantly = QSignalSpy(bar.image_apply_transform_instant)
    reset = QSignalSpy(bar.image_reset_transform)

    button = preview._aspect_btn if option == "aspect" else preview._bounds_btn
    button.click()

    assert button.isChecked() is enabled
    settings = bar._playback_settings
    saved = (
        settings.image_match_projection_aspect()
        if option == "aspect"
        else settings.image_constrain_to_frame()
    )
    assert saved is enabled
    current = preview.current_transform()
    if option == "aspect":
        assert current == IDENTITY_IMAGE_TRANSFORM
    elif enabled:
        assert current == constrained
    else:
        assert current == previous
    assert applied.count() == 0
    assert applied_instantly.count() == 0
    assert reset.count() == 0

    preview._apply_btn.click()

    assert applied.count() == 1
    assert applied.at(0) == [current.zoom, current.norm_x, current.norm_y]
    assert applied_instantly.count() == 0
    assert reset.count() == 0
    assert projection_controls.errors == []


def test_volume_render_does_not_emit_control_intent(projection_controls):
    controls = projection_controls
    bar = controls.bar
    overlay = bar._ensure_fullscreen_overlay()
    bar_changes = QSignalSpy(bar.vol_slider.valueChanged)
    fullscreen_changes = QSignalSpy(overlay.volume_changed)

    controls.playback.set_volume(0.37)

    assert bar.vol_slider.value() == 37
    assert overlay.vol_slider.value() == 37
    assert bar_changes.count() == 0
    assert fullscreen_changes.count() == 0
    assert controls.errors == []


def test_shared_gate_blocks_bar_and_fullscreen_transport(projection_controls):
    controls = projection_controls
    bar = controls.bar
    overlay = bar._ensure_fullscreen_overlay()
    controls.media.toggle_play_pause = Mock()
    controls.media.set_audio_suppressed = Mock()
    controls.playback.begin_announcement()

    assert not bar.play_btn.isEnabled() and not overlay.play_btn.isEnabled()
    assert not bar.seek_slider.isEnabled() and not overlay.seek_slider.isEnabled()
    bar.play_btn.click()
    overlay.toggle_requested.emit()
    overlay.seek_requested.emit(1000)
    controls.media.toggle_play_pause.assert_not_called()
    assert controls.playback.transport_blocked and controls.playback.seek_blocked
    assert controls.errors == []


def test_playlist_controls_emit_intent_without_mutating_queue(projection_controls):
    controls = projection_controls
    bar = controls.bar
    controls.playback.commit_queue(controls.playback.new_queue([{}, {}, {}], index=1))
    bar._ensure_overlay_ready()
    intents = QSignalSpy(bar.playlist_navigate)
    bar.prev_btn.click()
    bar.next_btn.click()
    bar._on_panel_item_clicked(2)
    assert [intents.at(i)[0] for i in range(intents.count())] == [0, 2, 2]
    assert controls.playback.queue.index == 1


@pytest.mark.parametrize(
    ("start", "previous", "next_"),
    [(0, 163, 1), (33, 32, 34), (163, 162, 0)],
)
def test_shuffle_batch_desktop_and_fullscreen_navigate_visual_neighbors(
    projection_controls, monkeypatch, start, previous, next_,
):
    controls = projection_controls
    bar = controls.bar
    overlay = bar._ensure_fullscreen_overlay()
    monkeypatch.setattr("solin.controllers.projection_playback_operations.random.randrange", lambda _: start)
    items = [{"title": str(index + 1)} for index in range(164)]
    controls.playback.commit_queue(controls.playback.new_queue(items, ORDER_RANDOM, index=None))
    intents = QSignalSpy(bar.playlist_navigate)

    for view in (bar, overlay):
        assert view.prev_btn.isEnabled()
        assert view.next_btn.isEnabled()
        view.prev_btn.click()
        view.next_btn.click()

    assert [intents.at(i)[0] for i in range(intents.count())] == [previous, next_] * 2
    assert controls.playback.queue.index == start
    assert controls.playback.queue.items == tuple(items)

    controls.protection.set_enabled(True)
    controls.media.set_playing(True)
    assert all(not view.prev_btn.isEnabled() and not view.next_btn.isEnabled() for view in (bar, overlay))
    overlay.previous_requested.emit()
    overlay.next_requested.emit()
    assert intents.count() == 4
    controls.media.set_playing(False)


def test_explicit_shuffle_wrap_respects_current_order_without_driving_automatic_shuffle(
    projection_controls, monkeypatch,
):
    playback = projection_controls.playback
    items = [{}, {}, {}]
    monkeypatch.setattr("solin.controllers.projection_playback_operations.random.randrange", lambda _: 2)
    playback.commit_queue(playback.new_queue(items, ORDER_RANDOM, index=None))
    monkeypatch.setattr("solin.controllers.projection_playback_operations.random.choice", max)

    assert playback.can_navigate(1)
    assert playback.after_media_ended().index == 1

    for order in (ORDER_OFF, ORDER_NEXT):
        playback.set_order(order)
        assert not playback.can_navigate(1)
        assert playback.can_navigate(-1)
    playback.set_order(ORDER_RANDOM)
    assert playback.can_navigate(1)

    playback.commit_queue(playback.new_queue(items, ORDER_RANDOM, index=2))
    assert not playback.can_navigate(1)
    assert playback.can_navigate(-1)
    for entries in ([], items[:1]):
        playback.commit_queue(playback.new_queue(entries, ORDER_RANDOM, index=None))
        assert not playback.can_navigate(-1)
        assert not playback.can_navigate(1)

    with pytest.raises(ValueError):
        playback.new_queue(items, ORDER_NEXT, index=None)


def test_playlist_panel_reveals_active_row_on_each_open(request):
    host = QWidget()
    request.addfinalizer(host.deleteLater)
    host.resize(350, 420)
    panel = PlaylistPanel()
    layout = QHBoxLayout(host)
    layout.addWidget(panel)
    layout.addStretch()
    host.show()
    items = [{"title": str(index + 1)} for index in range(50)]
    active_index = 40
    panel.populate(items, active_index)
    viewport = panel._scroll.viewport()
    scrollbar = panel._scroll.verticalScrollBar()

    def assert_active_row_visible():
        row = panel._items[active_index]
        top = row.mapTo(viewport, QPoint()).y()
        assert 0 <= top and top + row.height() <= viewport.height()

    panel.open_panel()
    assert QSignalSpy(panel._anim.finished).wait(1000)
    assert_active_row_visible()

    active_index = 48
    panel.set_active(active_index)
    assert_active_row_visible()

    # Ordinary playback updates must leave the operator's scroll position alone.
    scrollbar.setValue(scrollbar.minimum())
    panel.set_active(active_index)
    active_index = 25
    panel.set_active(active_index)
    QTest.qWait(60)
    assert scrollbar.value() == scrollbar.minimum()

    panel.close_panel()
    assert QSignalSpy(panel._anim.finished).wait(1000)
    panel.open_panel()
    assert QSignalSpy(panel._anim.finished).wait(1000)
    assert_active_row_visible()


@pytest.mark.parametrize(
    ("source_type", "stored_ticks", "expected_type", "expected_ticks"),
    [("video", 50_000_000, "video", 50_000_000), ("", 0, "audio", 80_000_000)],
    ids=["explicit-type-and-stored-duration", "inferred-type-and-live-duration"],
)
def test_add_to_destination_emits_normalized_current_item(
    projection_controls, source_type, stored_ticks, expected_type, expected_ticks,
):
    controls = projection_controls
    controls.media.duration = 8_000
    source = {
        "id": "original-id",
        "title": "Projected media",
        "url": "https://example.test/media.mp3",
        "type": source_type,
        "key_symbol": "sjjm",
        "track": 12,
        "issue_tag": 20251200,
        "doc_id": 12345,
        "meps_language": 7,
        "major_multimedia_type": "AUDIO",
        "base_duration_ticks": stored_ticks,
        "start_trim_ticks": 10_000_000,
        "end_trim_ticks": 5_000_000,
        "image_framing": {"schema": 1, "zoom": 1.5},
    }
    controls.playback.commit_queue(controls.playback.new_queue([{}, source], index=1))
    bar = controls.bar
    bar._ensure_overlay_ready()
    requests = QSignalSpy(bar.add_to_destination_requested)

    bar.ov_add_destination_btn.click()

    assert requests.count() == 1
    (request,) = requests.at(0)
    assert isinstance(request, MediaDestinationRequest)
    assert request.title == source["title"]
    assert not request.can_play
    (asset,) = request.assets
    assert asset.title == source["title"]
    assert asset.source_id == source["url"]
    item = asset.item
    assert item is not None
    assert item["id"] and item["id"] != source["id"]
    assert item["type"] == expected_type
    assert item["base_duration_ticks"] == expected_ticks
    assert item["jw_identity_authoritative"] is True
    for key in (
        "url", "key_symbol", "track", "issue_tag", "doc_id", "meps_language",
        "major_multimedia_type", "start_trim_ticks", "end_trim_ticks", "image_framing",
    ):
        assert item[key] == source[key]
    assert controls.playback.queue.current_item["base_duration_ticks"] == stored_ticks


def test_add_to_destination_ignores_current_item_without_url(projection_controls):
    controls = projection_controls
    controls.media.duration = 8_000
    controls.playback.commit_queue(controls.playback.new_queue([{"title": "Unresolved media"}]))
    bar = controls.bar
    bar._ensure_overlay_ready()
    requests = QSignalSpy(bar.add_to_destination_requested)

    bar.ov_add_destination_btn.click()

    assert requests.count() == 0
    assert controls.errors == []


def test_add_to_destination_uses_persisted_projected_image(projection_controls, tmp_path):
    bar = projection_controls.bar
    image_path = tmp_path / "projected.png"
    image = QPixmap(2, 2)
    image.fill(QColor("white"))
    assert image.save(str(image_path))
    bar._profile_media_store.save_projected_image.return_value = str(image_path)
    bar.activate_image("Projected slide", image_path.read_bytes())
    requests = QSignalSpy(bar.add_to_destination_requested)

    bar.ov_add_destination_btn.click()

    assert requests.count() == 1
    (request,) = requests.at(0)
    assert isinstance(request, MediaDestinationRequest)
    assert request.title == "Projected slide"
    (asset,) = request.assets
    assert asset.source_id == str(image_path)
    assert asset.item is not None
    assert asset.item["type"] == "image"

    image_path.unlink()
    bar.ov_add_destination_btn.click()

    assert requests.count() == 1
    assert projection_controls.errors == []


def test_source_duration_is_published_without_reaching_into_playlist_widgets():
    signal = _Signal()
    host = type("ProjectionHost", (), {})()
    host._playback = SimpleNamespace(queue=SimpleNamespace(current_item={"id": "media-1"}))
    host.source_duration_discovered = signal

    projection_bar.ProjectionBar._on_source_duration_changed(host, 12_345)

    assert signal.emissions == [("media-1", 12_345)]


def test_source_duration_ignores_missing_items_and_invalid_values():
    signal = _Signal()
    host = type("ProjectionHost", (), {})()
    host._playback = SimpleNamespace(queue=SimpleNamespace(current_item=None))
    host.source_duration_discovered = signal

    projection_bar.ProjectionBar._on_source_duration_changed(host, 12_345)
    projection_bar.ProjectionBar._on_source_duration_changed(host, 0)

    assert signal.emissions == []


def test_preview_idle_path_accepts_only_existing_local_visual_media(tmp_path):
    video = tmp_path / "idle.mp4"
    video.write_bytes(b"video")
    host = type("ProjectionHost", (), {})()
    host._is_audio = False
    host._mode = "video"
    host._playback = SimpleNamespace(queue=SimpleNamespace(index=0, items=[{"url": str(video)}]))

    assert ProjectionPlaylistMixin._resolve_idle_path(host) == str(video)

    host._playback.queue.items = [{"url": "https://example.test/idle.mp4"}]
    assert ProjectionPlaylistMixin._resolve_idle_path(host) == ""

    host._playback.queue.items = [{"url": str(video)}]
    host._is_audio = True
    assert ProjectionPlaylistMixin._resolve_idle_path(host) == ""


class _CaptureQueue:
    def __init__(self):
        self.requests = []
        self.covers = []
        self.has_artwork = False

    def has_real_thumb(self, _index):
        return self.has_artwork

    def request(self, *args):
        self.requests.append(args)

    def feed_live_cover(self, *args):
        self.covers.append(args)
        return True


class _CaptureHost(ProjectionPlaylistMixin):
    def __init__(self):
        self._live_thumb_captured = False
        self._mode = "video"
        self._playback = SimpleNamespace(queue=SimpleNamespace(index=0, items=[{"url": "clip.mp4", "type": "video"}]))
        self._thumbnail_sources = {}
        self._thumb_queue = _CaptureQueue()
        self._is_audio = False
        self._audio_cover_pixmap = None
        self.media = SimpleNamespace(local_path="clip.mp4")


def test_live_thumbnail_fallback_uses_queue_once_for_current_source():
    host = _CaptureHost()

    host._do_live_thumb_capture()
    host._do_live_thumb_capture()

    assert host._thumb_queue.requests == [(0, "clip.mp4", "video")]
    assert not host._live_thumb_captured


def test_live_thumbnail_does_not_repeat_previous_queue_extraction():
    host = _CaptureHost()
    host._request_thumbnail(0, host._playback.queue.items[0])
    # The first attempt may have failed. Its retry remains the queue's decision.
    host._do_live_thumb_capture()
    host._request_thumbnail(0, host._playback.queue.items[0])
    assert host._thumb_queue.requests == [(0, "clip.mp4", "video")]


def test_live_thumbnail_keeps_http_source_for_completed_cache_fallback():
    host = _CaptureHost()
    host._playback.queue.items[0]["url"] = "https://example.test/clip.mp4"
    host.media.local_path = "cache/completed.mp4"
    host._do_live_thumb_capture()
    assert host._thumb_queue.requests == [(0, "https://example.test/clip.mp4", "video")]


def test_live_audio_thumbnail_sources_cover_only_audio_intent():
    host = _CaptureHost()
    host._is_audio = True
    host._do_live_thumb_capture()
    assert host._thumb_queue.requests == [(0, "clip.mp4", "audio")]


def test_live_thumbnail_preserves_existing_artwork():
    host = _CaptureHost()
    host._thumb_queue.has_artwork = True
    host._do_live_thumb_capture()
    assert host._live_thumb_captured and host._thumb_queue.requests == []


@pytest.mark.parametrize("path", ["", "https://example.test/a.mp4", "rtsp://camera", "rtmp://live"])
def test_live_thumbnail_does_not_extract_remote_playback_path(path):
    host = _CaptureHost()
    host.media.local_path = path
    host._do_live_thumb_capture()
    assert host._thumb_queue.requests == []


@pytest.mark.parametrize("index", [-1, 1])
def test_live_thumbnail_ignores_invalid_playlist_index(index):
    host = _CaptureHost()
    host._playback.queue.index = index
    host._do_live_thumb_capture()
    assert host._thumb_queue.requests == []


def test_audio_cover_feeds_queue_even_after_previous_attempt():
    host = _CaptureHost()
    host._is_audio = True
    host._expanded = False
    host._request_thumbnail(0, host._playback.queue.items[0])
    cover = QPixmap(1, 1)

    ProjectionAudioMixin.set_cover_art(host, cover)

    assert host._thumb_queue.covers == [(0, cover)]


def test_canvas_change_before_player_preparation_preserves_lazy_surface(projection_controls):
    bar = projection_controls.bar
    bar.set_video_canvas_aspect(4 / 3)
    assert bar.overlay is None
    bar._ensure_overlay_ready()
    preview = bar.video_preview
    assert preview.native_surface is None
    preview.resize(1200, 600)
    preview.set_native_output_active(True)
    assert preview.native_surface.size().width() == 800
