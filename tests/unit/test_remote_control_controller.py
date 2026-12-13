from __future__ import annotations

import asyncio
from datetime import date, timedelta
from io import BytesIO
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch
import uuid

from PIL import Image
from PySide6.QtCore import QCoreApplication, QObject, Signal, QTranslator
import pytest

from solin.controllers.projection_playback_operations import (
    PlaybackEndAction,
    ProjectionPlaybackOperations,
)
from solin.controllers.remote_control_controller import (
    RemoteControlController,
    RemoteControlDependencies,
)
from solin.controllers.remote_media_adapter import RemoteMediaAdapter
from solin.core.foundation.constants import ORDER_OFF, ORDER_RANDOM
from solin.core.media.formats import MediaKind
from solin.core.media.thumbnail_identity import thumbnail_storage_id
from solin.core.meetings.tree_store import MeetingTreeOverview, MeetingTreeStore
from solin.core.projection.result import ProjectionResult, ProjectionResultStatus
from solin.core.remote_control.certificates import TLSCertificateStore
from solin.core.remote_control.features import (
    DEFAULT_TIMER_REMOTE_FEATURE_FLAGS,
    TimerRemoteFeatureFlags,
)
from solin.core.remote_control.media.contracts import (
    CatalogCollection,
    CatalogKind,
    CatalogNode,
    CatalogNodeKind,
    CommandErrorCode,
    NextCommand,
    PauseCommand,
    PlaybackState,
    PlayCommand,
    PreviousCommand,
    ProjectionOrigin,
    ProjectionSource,
    RemoteMediaKind,
    ResumeCommand,
    SeekCommand,
    SetVolumeCommand,
)
from solin.core.remote_control.media.state import ProjectionCommandSession
from solin.core.remote_control.media.thumbnails import render_media_placeholder_thumbnail
from solin.core.remote_control.runtime_status import RemoteControlRuntimeStatus
from solin.core.remote_control.security import RemoteScope
from solin.core.timer.models import (
    ClockConfig,
    Direction,
    MeetingSchedule,
    MeetingType,
    PartState,
    TimerSnapshot,
)
from solin.core.timer.pacing import PacingAvailability, PacingState
from solin.core.timer.pacing_models import PacingMode


_APP = QCoreApplication.instance() or QCoreApplication([])


class _Repository:
    def __init__(self, values: list[dict[str, Any]] | None = None) -> None:
        self.values = values or []
        self.listeners = []

    def load(self) -> list[dict[str, Any]]:
        return self.values

    def load_all(self) -> dict[str, Any]:
        return {"trees": {}}

    def subscribe(self, listener):
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)


class _WatchedStore(_Repository):
    def scan_root(self, _path: str) -> list[dict[str, Any]]:
        return []

    def load_playlist(self, _path: str) -> dict[str, Any]:
        raise AssertionError("No watched folder should be loaded")


class _ThumbnailStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def exists(self, item_id: str) -> bool:
        return self.path(item_id).is_file()

    def path(self, item_id: str) -> Path:
        return self.root / f"{item_id}.jpg"

    def save_bytes(self, item_id: str, data: bytes) -> Path:
        path = self.path(item_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


class _MediaThumbnailExtractor:
    def __init__(self) -> None:
        self.requests: list[tuple[str, MediaKind]] = []
        self.results: dict[MediaKind, bytes | None] = {}
        self.delay = 0.0
        self.stopped = False

    async def extract(self, location: str, media_kind: MediaKind) -> bytes | None:
        self.requests.append((location, media_kind))
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.results.get(media_kind)

    def shutdown(self) -> None:
        self.stopped = True


class _ProjectionSession:
    def __init__(self) -> None:
        self.state_type = "idle"
        self.state = {"type": "idle"}
        self.session_id = 0
        self.listeners = []

    def subscribe(self, listener):
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)


class _MediaController(QObject):
    volume_changed = Signal(float)
    state_changed = Signal(object)
    duration_changed = Signal(int)
    position_changed = Signal(int)
    error_occurred = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.duration = 0
        self.position = 0
        self.session_id = 0
        self.is_playing = False
        self.is_paused = False
        self.is_ended = False

    def play(self) -> None:
        self.is_playing = True
        self.is_paused = False

    def pause(self) -> None:
        self.is_playing = False
        self.is_paused = True

    def replay(self) -> None:
        self.position = 0
        self.play()


    def set_volume(self, volume: float) -> None:
        self.volume = volume
        self.volume_changed.emit(volume)

    def set_playback_rate(self, rate: float) -> None:
        self.playback_rate = rate

    def seek(self, position: int) -> None:
        self.position = position

    def set_audio_suppressed(self, suppressed: bool) -> None:
        self.audio_suppressed = suppressed


class _PlaybackSettings:
    def __init__(self) -> None:
        self._volume = 0.72

    def volume(self) -> float:
        return self._volume

    def set_volume(self, volume: float) -> None:
        self._volume = volume

    def speed(self) -> float:
        return 1.0

    def playback_order(self) -> str:
        return ORDER_OFF

    def loop_enabled(self) -> bool:
        return False


class _PlaybackProtection(QObject):
    lockedChanged = Signal()
    locked = False

    def __init__(self, media: _MediaController) -> None:
        super().__init__()
        self.media = media

    def allow_manual_projection_change(self, *, notify: bool) -> bool:
        return not self.locked

    def request_seek(self, position: int) -> bool:
        if self.locked:
            return False
        self.media.seek(position)
        return True


class _MediaProjection:
    def __init__(self) -> None:
        self.projected: tuple[list[dict[str, Any]], int] | None = None
        self.start_paused = False
        self.navigation_result = ProjectionResult(ProjectionResultStatus.ACCEPTED)

    def project_media_at_index(
        self, items: list[dict[str, Any]], index: int, *, notify: bool, start_paused: bool
    ) -> ProjectionResult:
        self.projected = (items, index)
        self.start_paused = start_paused
        return ProjectionResult(ProjectionResultStatus.ACCEPTED)

    def on_playlist_navigate(self, _index: int, *, notify: bool) -> ProjectionResult:
        return self.navigation_result

    def on_meeting_media_project(
        self, _media: object, *, notify: bool, start_paused: bool
    ) -> ProjectionResult:
        return ProjectionResult(ProjectionResultStatus.ACCEPTED)


class _TimerEngine(QObject):
    state_changed = Signal(dict)
    tick = Signal(dict)

    def __init__(self) -> None:
        super().__init__()
        self.schedule = SimpleNamespace(week_monday="2026-07-13", part_by_id=lambda _pid: None)

    @staticmethod
    def snapshot() -> TimerSnapshot:
        return TimerSnapshot(
            active=False,
            state=PartState.IDLE,
            direction=Direction.DOWN,
            active_part_id=None,
            active_part_title="",
            active_section=None,
            planned_seconds=0,
            elapsed_seconds=0.0,
            remaining_seconds=0.0,
            wall_clock_epoch=1_721_130_000.0,
        )


class _TimerOperations(QObject):
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.engine = _TimerEngine()
        self.time_format = "HH:mm:ss"
        self.session = SimpleNamespace(
            schedule=MeetingSchedule(week_monday="2026-07-13", meeting_type=MeetingType.MIDWEEK),
            clock_config=ClockConfig(),
            week_monday=date(2026, 7, 13),
            meeting_type=MeetingType.MIDWEEK,
            is_current_week=True,
        )

    def pacing_state(self) -> PacingState:
        return PacingState(PacingMode.OFF, PacingAvailability.MISSING_WINDOW)


def _controller(
    tmp_path: Path,
    playlists: list[dict[str, Any]],
    *,
    timer_feature_flags: TimerRemoteFeatureFlags = DEFAULT_TIMER_REMOTE_FEATURE_FLAGS,
    profile_remote_code: str | None = None,
):
    playlist_repository = _Repository(playlists)
    meeting_repository = MeetingTreeStore(tmp_path / "meeting-trees.json")
    watched_store = _WatchedStore()
    projection_session = _ProjectionSession()
    media_controller = _MediaController()
    playback_operations = ProjectionPlaybackOperations(
        media_controller, _PlaybackSettings(), _PlaybackProtection(media_controller)
    )
    media_projection = _MediaProjection()
    media_thumbnail_extractor = _MediaThumbnailExtractor()
    timer_operations = _TimerOperations()
    controller = RemoteControlController(
        RemoteControlDependencies(
            runtime_paths=SimpleNamespace(data_dir=tmp_path),
            active_profile_id="profile-1",
            active_profile_name="Main hall",
            active_profile_locale=lambda: "en",
            profile_remote_code=profile_remote_code,
            ensure_remote_code=Mock(return_value="K7M4"),
            settings=SimpleNamespace(
                enabled=lambda: False,
                media_enabled=lambda: True,
                timer_enabled=lambda: False,
                network_selection=lambda: None,
                location_name=lambda: "",
            ),
            media_credentials=SimpleNamespace(
                has_credentials=lambda: False,
                configured_username=lambda: "",
            ),
            timer_credentials=SimpleNamespace(
                has_credentials=lambda: False,
                configured_username=lambda: "",
            ),
            playlist_repository=playlist_repository,
            meeting_tree_store=meeting_repository,
            watched_folder_settings=SimpleNamespace(path=lambda: ""),
            watched_folder_playlist_store=watched_store,
            playlist_thumbnail_store=_ThumbnailStore(tmp_path / "playlist-thumbs"),
            meeting_thumbnail_store=_ThumbnailStore(tmp_path / "meeting-thumbs"),
            media_thumbnail_extractor=media_thumbnail_extractor,
            projection_session=projection_session,
            projection_playback=playback_operations,
            media_controller=media_controller,
            media_projection=media_projection,
            projection_stop=SimpleNamespace(stop_published_projection=lambda: True),
            timer_operations=timer_operations,
            timer_feature_flags=timer_feature_flags,
        ),
        None,
    )
    return controller, projection_session, playback_operations, media_controller, media_projection


def test_catalog_revision_stays_aligned_when_initial_public_catalog_is_empty(
    tmp_path: Path,
) -> None:
    controller, *_ = _controller(tmp_path, [])

    controller._media_adapter.refresh_catalog_synchronously()

    assert controller.media_state.catalog_revision == 1
    controller.stop()


def test_invalid_remote_catalog_does_not_escape_into_app_startup(tmp_path: Path) -> None:
    controller, *_ = _controller(tmp_path, [])
    controller._media_adapter._catalog = SimpleNamespace(
        build=lambda: (_ for _ in ()).throw(ValueError("duplicate node"))
    )

    controller._media_adapter.refresh_catalog_synchronously()

    assert controller.media_state.catalog_revision == 0
    controller.stop()


@pytest.mark.parametrize("profile_remote_code", [None, "T3Q9"])
def test_disabled_start_does_not_build_catalog_or_create_tls(
    tmp_path: Path, profile_remote_code: str | None,
) -> None:
    controller, *_ = _controller(tmp_path, [], profile_remote_code=profile_remote_code)
    reported: list[RemoteControlRuntimeStatus] = []
    controller.runtime_status_reported.connect(reported.append)
    builds = []
    controller._media_adapter._catalog.build = lambda: builds.append(True)

    controller.start()

    assert builds == []
    assert controller._media_adapter._catalog_refresh_inflight is None
    assert controller._tls_store is None
    controller._dependencies.ensure_remote_code.assert_not_called()
    routes = reported[-1].routes
    assert (routes.code if routes else None) == profile_remote_code
    assert controller.media_state.catalog_revision == 0
    controller.stop()


def test_stopped_controller_ignores_late_configuration_events(tmp_path: Path) -> None:
    controller, *_ = _controller(tmp_path, [])
    reported: list[RemoteControlRuntimeStatus] = []
    controller.runtime_status_reported.connect(reported.append)
    controller._dependencies.settings.enabled = lambda: True
    controller._dependencies.settings.media_enabled = lambda: False
    controller._dependencies.settings.timer_enabled = lambda: True
    controller._dependencies.settings.network_selection = object
    controller._dependencies.timer_credentials.has_credentials = lambda: True
    controller._resolve_selected_interface = lambda _selection: SimpleNamespace(
        ipv4_address="192.168.1.10"
    )
    identity = SimpleNamespace(
        trust_anchor_fingerprint_sha256="00",
        trust_certificate_der=lambda: b"certificate",
    )
    controller._tls_store = SimpleNamespace(load_or_create=lambda _address: identity)
    server = SimpleNamespace(
        is_running=True,
        binding=SimpleNamespace(
            timer_url="https://192.168.1.10:8765/remote/K7M4/timer/",
            setup_url="https://192.168.1.10:8765/remote/K7M4/setup/",
        ),
        stop=Mock(),
    )
    controller._start_server = lambda _identity: server

    controller.start()
    assert controller.is_running
    media = controller._media_sessions.create("media")
    timer = controller._timer_sessions.create("timer")
    controller.stop()
    reported.clear()

    server.stop.assert_called_once_with()
    assert controller._media_sessions.resolve(media.session_token) is None
    assert controller._timer_sessions.resolve(timer.session_token) is None

    controller.reconfigure()
    assert not controller.is_running

    controller.media_credentials_changed()
    controller.timer_credentials_changed()
    controller.on_language_changed("pt_BR")

    assert not controller.is_running
    assert reported == []


def test_reconfigure_reports_missing_credentials_without_setup_data(tmp_path: Path) -> None:
    controller, *_ = _controller(tmp_path, [])
    reported: list[RemoteControlRuntimeStatus] = []
    controller.runtime_status_reported.connect(reported.append)
    controller._dependencies.settings.enabled = lambda: True
    controller._dependencies.settings.network_selection = lambda: object()
    controller._resolve_selected_interface = lambda _selection: SimpleNamespace(
        ipv4_address="192.168.1.10"
    )
    try:
        controller.reconfigure()
        [status] = reported
        assert status.enabled
        assert not status.running
        assert status.status == "error"
        assert not status.media_access_url
        assert not status.timer_access_url
        assert not status.certificate_der
    finally:
        controller.stop()


def test_enabled_media_start_publishes_catalog_before_starting_server(tmp_path: Path) -> None:
    controller, *_ = _controller(tmp_path, [])
    controller._dependencies.settings.enabled = lambda: True
    controller._dependencies.settings.media_enabled = lambda: True
    controller._dependencies.settings.network_selection = lambda: object()
    controller._dependencies.media_credentials.has_credentials = lambda: True
    controller._resolve_selected_interface = lambda _selection: SimpleNamespace(
        ipv4_address="192.168.1.10"
    )
    identity = SimpleNamespace(
        trust_anchor_fingerprint_sha256="00",
        trust_certificate_der=lambda: b"certificate",
    )
    controller._tls_store = SimpleNamespace(load_or_create=lambda _address: identity)
    started_at_revisions = []
    server = SimpleNamespace(
        is_running=True,
        binding=SimpleNamespace(
            host="192.168.1.10",
            media_url="https://192.168.1.10:8765/remote/K7M4/media/",
            timer_url="https://192.168.1.10:8765/remote/K7M4/timer/",
            setup_url="https://192.168.1.10:8765/remote/K7M4/setup/",
        ),
    )

    def start_server(_identity):
        started_at_revisions.append(controller.media_state.catalog_revision)
        return server

    controller._start_server = start_server

    controller.start()

    assert controller._server is None
    assert controller._media_adapter._catalog_refresh_inflight is not None
    deadline = time.monotonic() + 2
    while controller._media_adapter._catalog_refresh_inflight is not None:
        _APP.processEvents()
        time.sleep(0.001)
        assert time.monotonic() < deadline
    for _ in range(5):
        _APP.processEvents()

    assert started_at_revisions == [1]
    assert controller._server is server
    controller._server = None
    controller.stop()


def test_timer_only_start_launches_immediately_without_waiting_on_media_catalog(
    tmp_path: Path,
) -> None:
    controller, *_ = _controller(tmp_path, [])
    reported: list[RemoteControlRuntimeStatus] = []
    controller.runtime_status_reported.connect(reported.append)
    builds: list[bool] = []
    controller._media_adapter._catalog.build = lambda: builds.append(True)
    controller._dependencies.settings.enabled = lambda: True
    controller._dependencies.settings.media_enabled = lambda: False
    controller._dependencies.settings.timer_enabled = lambda: True
    controller._dependencies.settings.network_selection = lambda: object()
    controller._dependencies.timer_credentials.has_credentials = lambda: True
    controller._resolve_selected_interface = lambda _selection: SimpleNamespace(
        ipv4_address="192.168.1.10"
    )
    identity = SimpleNamespace(
        trust_anchor_fingerprint_sha256="00",
        trust_certificate_der=lambda: b"certificate",
    )
    controller._tls_store = SimpleNamespace(load_or_create=lambda _address: identity)
    server = SimpleNamespace(
        is_running=True,
        binding=SimpleNamespace(
            host="192.168.1.10",
            media_url="https://192.168.1.10:8765/remote/K7M4/media/",
            timer_url="https://192.168.1.10:8765/remote/K7M4/timer/",
            setup_url="https://192.168.1.10:8765/remote/K7M4/setup/",
        ),
    )
    controller._start_server = lambda _identity: server

    controller.start()

    assert builds == []
    assert controller._server is server
    assert controller.timer_active is True
    assert controller.media_active is False
    [status] = reported
    assert status.running
    assert status.timer_running
    assert not status.media_running
    assert status.timer_access_url == server.binding.timer_url
    assert status.setup_url == server.binding.setup_url
    assert status.certificate_der == identity.trust_certificate_der()
    assert not status.media_access_url
    controller._server = None
    controller.stop()


def test_enabling_media_while_timer_runs_keeps_server_up_and_syncs_modules_when_ready(
    tmp_path: Path,
) -> None:
    controller, *_ = _controller(tmp_path, [])
    media_enabled = False
    controller._dependencies.settings.enabled = lambda: True
    controller._dependencies.settings.media_enabled = lambda: media_enabled
    controller._dependencies.settings.timer_enabled = lambda: True
    controller._dependencies.settings.network_selection = lambda: object()
    controller._dependencies.media_credentials.has_credentials = lambda: True
    controller._dependencies.timer_credentials.has_credentials = lambda: True
    controller._resolve_selected_interface = lambda _selection: SimpleNamespace(
        ipv4_address="192.168.1.10"
    )
    identity = SimpleNamespace(
        trust_anchor_fingerprint_sha256="00",
        trust_certificate_der=lambda: b"certificate",
    )
    controller._tls_store = SimpleNamespace(load_or_create=lambda _address: identity)
    events: list[str] = []
    server = SimpleNamespace(
        is_running=True,
        binding=SimpleNamespace(
            host="192.168.1.10",
            media_url="https://192.168.1.10:8765/remote/K7M4/media/",
            timer_url="https://192.168.1.10:8765/remote/K7M4/timer/",
            setup_url="https://192.168.1.10:8765/remote/K7M4/setup/",
        ),
        sync_module_states=lambda: events.append("sync") or None,
        publish_snapshot=lambda scope=None: events.append(f"publish:{scope.value if scope else 'all'}"),
        stop=lambda: events.append("stop"),
    )
    start_calls = 0

    def start_server(_identity):
        nonlocal start_calls
        start_calls += 1
        return server

    controller._start_server = start_server
    controller.start()
    assert start_calls == 1
    assert controller.timer_active is True
    assert controller.media_active is False

    media_enabled = True
    controller.reconfigure()

    assert start_calls == 1
    assert "stop" not in events
    assert controller.timer_active is True
    deadline = time.monotonic() + 2
    while not controller.media_active:
        _APP.processEvents()
        time.sleep(0.001)
        assert time.monotonic() < deadline

    assert start_calls == 1
    assert "stop" not in events
    assert "sync" in events
    assert "publish:media" in events
    assert controller.media_active is True
    assert controller.timer_active is True
    controller._server = None
    controller.stop()


def test_scoped_credential_rotation_revokes_only_matching_scope(tmp_path: Path) -> None:
    controller, *_ = _controller(tmp_path, [])
    revoked_scopes: list[RemoteScope | None] = []
    profile_scopes: list[RemoteScope | None] = []
    server = SimpleNamespace(
        is_running=True,
        binding=SimpleNamespace(
            host="192.168.1.10",
            media_url="https://192.168.1.10:8765/remote/K7M4/media/",
            timer_url="https://192.168.1.10:8765/remote/K7M4/timer/",
            setup_url="https://192.168.1.10:8765/remote/K7M4/setup/",
        ),
        revoke_all_sessions=lambda scope=None: revoked_scopes.append(scope) or None,
        publish_profile=lambda scope=None: profile_scopes.append(scope),
        sync_module_states=lambda: None,
        publish_snapshot=lambda _scope=None: None,
    )
    controller._dependencies.settings.enabled = lambda: True
    controller._dependencies.settings.media_enabled = lambda: False
    controller._dependencies.settings.timer_enabled = lambda: True
    controller._dependencies.settings.network_selection = lambda: object()
    controller._dependencies.timer_credentials.has_credentials = lambda: True
    controller._resolve_selected_interface = lambda _selection: SimpleNamespace(
        ipv4_address="192.168.1.10"
    )
    controller._server = server

    initial_timer_gen = controller._timer_sessions.generation
    initial_media_gen = controller._media_sessions.generation

    controller.media_credentials_changed()
    assert revoked_scopes == [RemoteScope.MEDIA]
    assert controller._media_sessions.generation == initial_media_gen + 1
    assert controller._timer_sessions.generation == initial_timer_gen

    controller.timer_credentials_changed()
    assert revoked_scopes == [RemoteScope.MEDIA, RemoteScope.TIMER]
    assert controller._timer_sessions.generation == initial_timer_gen + 1
    assert profile_scopes == [RemoteScope.TIMER]

    controller._server = None
    controller.stop()


def test_view_only_timer_feature_flag_starts_without_saved_timer_credentials(
    tmp_path: Path,
) -> None:
    controller, *_ = _controller(
        tmp_path,
        [],
        timer_feature_flags=TimerRemoteFeatureFlags(require_credentials=False),
    )
    controller._dependencies.settings.enabled = lambda: True
    controller._dependencies.settings.media_enabled = lambda: False
    controller._dependencies.settings.timer_enabled = lambda: True
    controller._dependencies.settings.network_selection = lambda: object()
    controller._dependencies.timer_credentials.has_credentials = lambda: False
    controller._resolve_selected_interface = lambda _selection: SimpleNamespace(
        ipv4_address="192.168.1.10"
    )
    identity = SimpleNamespace(
        trust_anchor_fingerprint_sha256="00",
        trust_certificate_der=lambda: b"certificate",
    )
    controller._tls_store = SimpleNamespace(load_or_create=lambda _address: identity)
    server = SimpleNamespace(
        is_running=True,
        binding=SimpleNamespace(
            host="192.168.1.10",
            media_url="https://192.168.1.10:8765/remote/K7M4/media/",
            timer_url="https://192.168.1.10:8765/remote/K7M4/timer/",
            setup_url="https://192.168.1.10:8765/remote/K7M4/setup/",
        ),
    )
    controller._start_server = lambda _identity: server

    controller.start()

    assert controller.timer_active is True
    controller._server = None
    controller.stop()


def test_real_server_wiring_builds_media_and_timer_modules_cleanly(tmp_path: Path) -> None:
    controller, *_ = _controller(tmp_path, [])
    identity = TLSCertificateStore(tmp_path / "tls").load_or_create("192.168.1.10")
    captured_bindings = []

    with patch(
        "solin.core.remote_control.server.RemoteControlServer.start",
        side_effect=lambda binding, **_kw: captured_bindings.append(binding),
    ):
        server = controller._start_server(identity)
        controller._start_server(identity)

    controller._dependencies.ensure_remote_code.assert_called_once_with()
    assert len(captured_bindings) == 2
    assert captured_bindings[0].routes == captured_bindings[1].routes
    assert captured_bindings[0].media_url == "https://192.168.1.10:8765/remote/K7M4/media/"
    assert captured_bindings[0].timer_url == "https://192.168.1.10:8765/remote/K7M4/timer/"
    assert len(server._dependencies.modules) == 2
    assert [m.scope for m in server._dependencies.modules] == [
        RemoteScope.MEDIA,
        RemoteScope.TIMER,
    ]
    controller.stop()


def test_explicit_invalidation_marks_catalog_dirty_without_building_while_disabled(
    tmp_path: Path,
) -> None:
    controller, *_ = _controller(tmp_path, [])
    adapter = controller._media_adapter
    initial_generation = adapter._catalog_refresh_generation

    controller.invalidate_media_catalog()

    assert adapter._catalog_refresh_generation == initial_generation + 1
    assert adapter._catalog_dirty is True
    assert adapter._catalog_refresh_timer.isActive() is False
    controller.stop()


def test_catalog_invalidated_while_disabled_is_rebuilt_before_reenable(
    tmp_path: Path,
) -> None:
    playlists = [{"id": "playlist-1", "name": "Initial", "items": []}]
    controller, *_ = _controller(tmp_path, playlists)
    adapter = controller._media_adapter
    adapter.refresh_catalog_synchronously()
    initial_revision = controller.media_state.catalog_revision
    enabled = False
    controller._dependencies.settings.enabled = lambda: enabled
    controller._dependencies.settings.media_enabled = lambda: True
    controller._dependencies.settings.network_selection = lambda: object()
    controller._dependencies.media_credentials.has_credentials = lambda: True
    controller._resolve_selected_interface = lambda _selection: SimpleNamespace(
        ipv4_address="192.168.1.10"
    )
    controller._tls_store = SimpleNamespace(
        load_or_create=lambda _address: SimpleNamespace(
            trust_anchor_fingerprint_sha256="00",
            trust_certificate_der=lambda: b"cert",
        )
    )
    started_at_revisions: list[int] = []
    server = SimpleNamespace(
        is_running=True,
        binding=SimpleNamespace(
            host="192.168.1.10",
            media_url="https://192.168.1.10:8765/remote/K7M4/media/",
            timer_url="https://192.168.1.10:8765/remote/K7M4/timer/",
            setup_url="https://192.168.1.10:8765/remote/K7M4/setup/",
        ),
    )
    controller._start_server = lambda _identity: (
        started_at_revisions.append(controller.media_state.catalog_revision) or server
    )

    playlists[0]["name"] = "Updated while disabled"
    adapter._schedule_catalog_refresh()

    assert adapter._catalog_dirty is True
    assert adapter._catalog_refresh_inflight is None

    enabled = True
    controller.reconfigure()

    assert controller._server is None
    deadline = time.monotonic() + 2
    while adapter._catalog_refresh_inflight is not None:
        _APP.processEvents()
        time.sleep(0.001)
        assert time.monotonic() < deadline
    for _ in range(5):
        _APP.processEvents()

    assert adapter._catalog_dirty is False
    assert controller.media_state.catalog_revision > initial_revision
    assert started_at_revisions == [controller.media_state.catalog_revision]
    controller._server = None
    controller.stop()


def test_repository_catalog_refresh_runs_outside_qt_thread(tmp_path: Path) -> None:
    controller, *_ = _controller(tmp_path, [])
    adapter = controller._media_adapter
    adapter._active = True
    caller_thread = threading.get_ident()
    worker_threads: list[int] = []
    original_build = adapter._catalog.build

    def build():
        worker_threads.append(threading.get_ident())
        return original_build()

    adapter._catalog.build = build
    adapter._schedule_catalog_refresh()
    adapter._catalog_refresh_timer.stop()
    adapter._start_catalog_refresh()

    deadline = time.monotonic() + 2
    while adapter._catalog_refresh_inflight is not None:
        _APP.processEvents()
        time.sleep(0.001)
        assert time.monotonic() < deadline

    assert worker_threads
    assert all(thread_id != caller_thread for thread_id in worker_threads)
    assert controller.media_state.catalog_revision == 1
    controller.stop()


def test_catalog_invalidation_during_scan_keeps_single_debounced_followup(
    tmp_path: Path,
    monkeypatch,
) -> None:
    controller, *_ = _controller(tmp_path, [])
    adapter = controller._media_adapter
    adapter._active = True
    scheduled = []
    monkeypatch.setattr(
        "solin.controllers.remote_media_adapter.QTimer.singleShot",
        lambda delay, callback: scheduled.append((delay, callback)),
    )
    adapter._catalog_refresh_generation = 2
    adapter._catalog_refresh_inflight = (1, object())  # type: ignore[assignment]
    adapter._catalog_refresh_pending = False
    adapter._catalog_refresh_timer.start()

    adapter._on_catalog_build_completed(1, None, None)

    assert adapter._catalog_refresh_timer.isActive()
    assert scheduled == []
    adapter._catalog_refresh_timer.stop()
    adapter._catalog_refresh_inflight = None
    controller.stop()


def test_catalog_invalidation_during_scan_does_not_retry_after_disable(
    tmp_path: Path,
) -> None:
    controller, *_ = _controller(tmp_path, [])
    adapter = controller._media_adapter
    adapter._active = True
    started = threading.Event()
    release = threading.Event()
    build_calls: list[bool] = []
    original_build = adapter._catalog.build

    def build():
        build_calls.append(True)
        started.set()
        assert release.wait(timeout=2)
        return original_build()

    adapter._catalog.build = build
    adapter._schedule_catalog_refresh()
    adapter._catalog_refresh_timer.stop()
    adapter._start_catalog_refresh()
    assert started.wait(timeout=1)

    adapter.set_active(False)
    adapter._schedule_catalog_refresh()
    release.set()

    deadline = time.monotonic() + 2
    while adapter._catalog_refresh_inflight is not None:
        _APP.processEvents()
        time.sleep(0.001)
        assert time.monotonic() < deadline
    for _ in range(5):
        _APP.processEvents()

    assert build_calls == [True]
    assert adapter._catalog_dirty is True
    assert adapter._catalog_refresh_timer.isActive() is False
    controller.stop()


def test_superseded_catalog_build_cannot_replace_the_published_private_view(
    tmp_path: Path,
) -> None:
    first_path = tmp_path / "first.mp4"
    second_path = tmp_path / "second.mp4"
    first_path.write_bytes(b"first")
    second_path.write_bytes(b"second")
    playlist = {
        "id": "playlist-1",
        "name": "Program",
        "items": [
            {
                "id": "media-1",
                "title": "Opening",
                "type": "video",
                "url": str(first_path),
            }
        ],
    }
    controller, *_rest, media_projection = _controller(tmp_path, [playlist])
    adapter = controller._media_adapter
    adapter._active = True
    adapter.refresh_catalog_synchronously()
    published_revision = controller.media_state.catalog_revision
    playlist["items"][0]["url"] = str(second_path)
    superseded = adapter._catalog.build()
    adapter._catalog_refresh_generation = 2
    adapter._catalog_refresh_inflight = (1, object())  # type: ignore[assignment]
    adapter._catalog_refresh_timer.start()

    adapter._on_catalog_build_completed(1, superseded, None)

    command = PlayCommand(
        str(uuid.uuid4()),
        ProjectionOrigin(ProjectionSource.PLAYLIST, "playlist-1", "media-1"),
        published_revision,
    )
    assert adapter._execute_command(command) is None
    assert media_projection.projected is not None
    assert media_projection.projected[0][0]["url"] == str(first_path)
    assert controller.media_state.catalog_revision == published_revision
    adapter._catalog_refresh_timer.stop()
    controller.stop()


def test_synchronous_catalog_refresh_supersedes_an_inflight_build(
    tmp_path: Path,
    monkeypatch,
) -> None:
    first_path = tmp_path / "first.mp4"
    second_path = tmp_path / "second.mp4"
    third_path = tmp_path / "third.mp4"
    for path in (first_path, second_path, third_path):
        path.write_bytes(path.stem.encode())
    playlist = {
        "id": "playlist-1",
        "name": "Program",
        "items": [
            {
                "id": "media-1",
                "title": "Opening",
                "type": "video",
                "url": str(first_path),
            }
        ],
    }
    controller, *_rest, media_projection = _controller(tmp_path, [playlist])
    adapter = controller._media_adapter
    adapter._active = True
    adapter.refresh_catalog_synchronously()

    playlist["items"][0]["url"] = str(second_path)
    superseded = adapter._catalog.build()
    inflight_generation = adapter._catalog_refresh_generation
    adapter._catalog_refresh_inflight = (inflight_generation, object())  # type: ignore[assignment]
    scheduled = []
    monkeypatch.setattr(
        "solin.controllers.remote_media_adapter.QTimer.singleShot",
        lambda delay, callback: scheduled.append((delay, callback)),
    )

    playlist["items"][0]["url"] = str(third_path)
    adapter.refresh_catalog_synchronously()
    published_revision = controller.media_state.catalog_revision
    adapter._on_catalog_build_completed(inflight_generation, superseded, None)

    command = PlayCommand(
        str(uuid.uuid4()),
        ProjectionOrigin(ProjectionSource.PLAYLIST, "playlist-1", "media-1"),
        published_revision,
    )
    assert adapter._execute_command(command) is None
    assert media_projection.projected is not None
    assert media_projection.projected[0][0]["url"] == str(third_path)
    assert controller.media_state.catalog_revision == published_revision
    assert len(scheduled) == 1
    controller.stop()


def test_catalog_commit_is_atomic_for_public_and_private_readers(tmp_path: Path) -> None:
    media_path = tmp_path / "video.mp4"
    media_path.write_bytes(b"video")
    playlist = {
        "id": "playlist-1",
        "name": "Program",
        "items": [
            {
                "id": "media-1",
                "title": "Opening",
                "type": "video",
                "url": str(media_path),
            }
        ],
    }
    controller, *_ = _controller(tmp_path, [playlist])
    adapter = controller._media_adapter
    build = adapter._catalog.build()
    public_published = threading.Event()
    allow_private_publish = threading.Event()
    reader_completed = threading.Event()
    original_publish = adapter._catalog.publish

    def paused_publish(candidate, *, revision=None):
        public_published.set()
        assert allow_private_publish.wait(timeout=2)
        return original_publish(candidate, revision=revision)

    adapter._catalog.publish = paused_publish
    commit_thread = threading.Thread(target=adapter._commit_catalog_build, args=(build,))
    commit_thread.start()
    assert public_published.wait(timeout=2)

    observed: list[tuple[int, str]] = []

    def read_published_catalog() -> None:
        revision = controller.media_state.catalog_revision
        resolved = adapter._catalog.resolve_play(
            PlayCommand(
                str(uuid.uuid4()),
                ProjectionOrigin(ProjectionSource.PLAYLIST, "playlist-1", "media-1"),
                revision,
            )
        )
        observed.append((revision, resolved.current_item["url"]))
        reader_completed.set()

    reader_thread = threading.Thread(target=read_published_catalog)
    reader_thread.start()
    assert not reader_completed.wait(timeout=0.05)
    allow_private_publish.set()
    commit_thread.join(timeout=2)
    reader_thread.join(timeout=2)

    assert not commit_thread.is_alive()
    assert not reader_thread.is_alive()
    assert observed == [(1, str(media_path))]
    controller.stop()


def test_language_change_publishes_profile_and_schedules_localized_catalog(
    tmp_path: Path,
    compiled_translation_catalogs: Path,
    request: pytest.FixtureRequest,
) -> None:
    controller, *_ = _controller(tmp_path, [])
    request.addfinalizer(controller.stop)
    statuses: list[RemoteControlRuntimeStatus] = []
    controller.runtime_status_reported.connect(statuses.append)
    controller.start()
    [initial_status] = statuses

    translator = QTranslator()
    assert translator.load(str(compiled_translation_catalogs / "solin_pt_BR.qm"))
    events: list[str] = []
    controller._server = SimpleNamespace(
        publish_profile=lambda: events.append("profile"),
        publish_snapshot=lambda _scope=None: events.append("snapshot"),
        stop=lambda: None,
    )
    controller._media_adapter._active = True
    assert _APP.installTranslator(translator)
    try:
        controller.on_language_changed("pt_BR")
    finally:
        _APP.removeTranslator(translator)

    _, translated_status = statuses
    assert translated_status.message != initial_status.message
    assert translated_status.status == initial_status.status
    assert controller._media_localization["locale"] == "pt-BR"
    assert controller._timer_localization["locale"] == "pt-BR"
    assert events == ["profile"]
    assert controller._media_adapter._catalog_refresh_timer.isActive()


def test_playback_origins_must_resolve_against_the_public_catalog(tmp_path: Path) -> None:
    controller, *_ = _controller(tmp_path, [])
    adapter = controller._media_adapter
    controller.media_state.update_catalog(
        (
            CatalogCollection(
                "linked-1",
                CatalogKind.LINKED_FOLDER,
                "Linked",
                nodes=(
                    CatalogNode(
                        "media-1",
                        CatalogNodeKind.MEDIA,
                        "Opening",
                    ),
                ),
            ),
        )
    )

    public_origin = adapter._origin_from_item(
        {
            "origin_kind": "linked_folder",
            "origin_container_id": "linked-1",
            "origin_item_id": "media-1",
        },
        0,
    )
    private_origin = adapter._origin_from_item(
        {
            "origin_kind": "linked_folder",
            "origin_container_id": r"C:\Private\Meeting media",
            "origin_item_id": "media-1",
        },
        0,
    )

    assert public_origin == ProjectionOrigin(
        ProjectionSource.LINKED_FOLDER,
        "linked-1",
        "media-1",
    )
    assert private_origin == ProjectionOrigin(
        ProjectionSource.TEMPORARY,
        node_id="queue-0",
    )
    assert "Private" not in str(private_origin.to_dict())
    controller.stop()


def test_runtime_reconciliation_recovers_and_fails_closed_with_the_interface(
    tmp_path: Path,
    monkeypatch,
) -> None:
    controller, *_ = _controller(tmp_path, [])
    settings = controller._dependencies.settings
    settings.enabled = lambda: True
    settings.media_enabled = lambda: True
    settings.network_selection = lambda: object()
    controller._dependencies.media_credentials.has_credentials = lambda: True
    reconciliations: list[str] = []
    monkeypatch.setattr(controller, "reconfigure", lambda: reconciliations.append("run"))

    monkeypatch.setattr(
        controller,
        "_resolve_selected_interface",
        lambda _selection: object(),
    )
    controller._reconcile_runtime()

    controller._server = SimpleNamespace(is_running=True)
    monkeypatch.setattr(
        controller,
        "_resolve_selected_interface",
        lambda _selection: None,
    )
    controller._reconcile_runtime()

    assert reconciliations == ["run", "run"]
    controller._server = None
    controller.stop()


def test_play_resolves_private_media_and_annotates_the_projection_queue(
    tmp_path: Path,
) -> None:
    media_path = tmp_path / "opening.mp4"
    media_path.write_bytes(b"media")
    playlist = {
        "id": "playlist-1",
        "name": "Program",
        "items": [
            {
                "id": "media-1",
                "title": "Opening",
                "type": "video",
                "url": str(media_path),
            }
        ],
    }
    controller, *_rest, media_projection = _controller(tmp_path, [playlist])
    adapter = controller._media_adapter
    adapter.refresh_catalog_synchronously()
    command = PlayCommand(
        str(uuid.uuid4()),
        ProjectionOrigin(ProjectionSource.PLAYLIST, "playlist-1", "media-1"),
        controller.media_state.catalog_revision,
    )

    error = adapter._execute_command(command)

    assert error is None
    assert media_projection.projected is not None
    queue, index = media_projection.projected
    assert index == 0
    assert queue[0]["url"] == str(media_path)
    assert queue[0]["origin_kind"] == "playlist"
    controller.stop()


def test_play_uses_the_exact_private_catalog_published_to_remote_clients(
    tmp_path: Path,
) -> None:
    first_path = tmp_path / "first.mp4"
    second_path = tmp_path / "second.mp4"
    first_path.write_bytes(b"first")
    second_path.write_bytes(b"second")
    playlist = {
        "id": "playlist-1",
        "name": "Program",
        "items": [
            {
                "id": "media-1",
                "title": "Opening",
                "type": "video",
                "url": str(first_path),
            }
        ],
    }
    controller, *_rest, media_projection = _controller(tmp_path, [playlist])
    adapter = controller._media_adapter
    adapter.refresh_catalog_synchronously()
    published_revision = controller.media_state.catalog_revision
    playlist["items"][0]["url"] = str(second_path)
    command = PlayCommand(
        str(uuid.uuid4()),
        ProjectionOrigin(ProjectionSource.PLAYLIST, "playlist-1", "media-1"),
        published_revision,
    )

    error = adapter._execute_command(command)

    assert error is None
    assert media_projection.projected is not None
    assert media_projection.projected[0][0]["url"] == str(first_path)
    assert controller.media_state.catalog_revision == published_revision

    adapter.refresh_catalog_synchronously()
    assert controller.media_state.catalog_revision == published_revision + 1
    stale_error = adapter._execute_command(command)
    assert stale_error is not None
    assert stale_error.code is CommandErrorCode.CATALOG_STALE

    refreshed_command = PlayCommand(
        str(uuid.uuid4()),
        command.origin,
        controller.media_state.catalog_revision,
    )
    assert adapter._execute_command(refreshed_command) is None
    assert media_projection.projected[0][0]["url"] == str(second_path)
    controller.stop()


def test_playback_snapshot_mirrors_desktop_queue_capabilities_and_position(
    tmp_path: Path,
) -> None:
    controller, session, playback_operations, media, _projection = _controller(tmp_path, [])
    adapter = controller._media_adapter
    controller.media_state.update_catalog(
        (
            CatalogCollection(
                "playlist-1",
                CatalogKind.PLAYLIST,
                "Program",
                nodes=(
                    CatalogNode(
                        "media-1",
                        CatalogNodeKind.MEDIA,
                        "Opening",
                        thumbnail_id="thumb-media-1",
                    ),
                ),
            ),
        )
    )
    session.state_type = "video"
    session.state = {
        "type": "video",
        "title": "Opening",
        "is_audio": False,
        "origin": {
            "kind": "playlist",
            "container_id": "playlist-1",
            "item_id": "media-1",
        },
    }
    session.session_id = 7
    media.session_id = 9
    media.duration = 120_000
    media.position = 23_000
    media.is_playing = True
    playback_operations.commit_queue(playback_operations.new_queue([
        {
            "id": "media-1",
            "title": "Opening",
            "type": "video",
            "origin_kind": "playlist",
            "origin_container_id": "playlist-1",
            "origin_item_id": "media-1",
        }
    ]))

    adapter._refresh_playback()
    playback = controller.media_state.playback

    assert playback.state is PlaybackState.PLAYING
    assert playback.playback_session_id == "projection-7-media-9"
    assert playback.media_kind is RemoteMediaKind.VIDEO
    assert playback.position_ms == 23_000
    assert playback.duration_ms == 120_000
    assert playback.volume == 72
    assert playback.capabilities.can_pause is True
    assert playback.queue[0].origin == ProjectionOrigin(
        ProjectionSource.PLAYLIST,
        "playlist-1",
        "media-1",
    )
    assert playback.queue[0].thumbnail_id == "thumb-media-1"
    controller.stop()


def test_generated_talk_theme_is_exposed_as_screen_media() -> None:
    assert (
        RemoteMediaAdapter._media_kind_for_state(
            "image",
            {"generated_kind": "talk_theme"},
        )
        is RemoteMediaKind.SCREEN
    )
    assert (
        RemoteMediaAdapter._media_kind_for_state(
            "image",
            {},
        )
        is RemoteMediaKind.IMAGE
    )


def test_persisted_meeting_cover_is_exposed_as_normalized_collection_thumbnail(
    tmp_path: Path,
) -> None:
    controller, *_ = _controller(tmp_path, [])
    adapter = controller._media_adapter
    cover = BytesIO()
    Image.new("RGB", (400, 600), (32, 104, 176)).save(cover, "PNG")
    controller._dependencies.meeting_tree_store.save(
        "mwb:2026-07-13:E:1",
        [],
        "canonical",
        overview=MeetingTreeOverview(
            title="Life and Ministry",
            cover_bytes=cover.getvalue(),
        ),
    )
    adapter.refresh_catalog_synchronously()

    collection = controller.media_state.catalog.collections[0]
    data = asyncio.run(adapter._load_collection_thumbnail("meeting", collection.id))

    assert collection.thumbnail_id is not None
    assert data is not None and data.startswith(b"\xff\xd8")
    assert asyncio.run(adapter._load_collection_thumbnail("playlist", collection.id)) is None
    controller.stop()


def test_resolved_meeting_artwork_is_generated_on_first_remote_request(
    tmp_path: Path,
) -> None:
    controller, *_ = _controller(tmp_path, [])
    adapter = controller._media_adapter
    thumbnail_url = "https://media.example.test/private/song-thumb.jpg?token=secret"
    video_url = "https://media.example.test/private/song.mp4?token=secret"
    controller._dependencies.meeting_tree_store.save(
        "mwb:2026-07-13:T:20260700",
        [
            {
                "id": "song-34",
                "type": "media",
                "title": "34. Andarei em integridade",
                "media_type": "video",
                "resolved_url": video_url,
                "thumbnail_url": thumbnail_url,
                "media_ref": {
                    "mime_type": "video/mp4",
                    "key_symbol": "sjjm",
                    "track": 34,
                },
                "children": [],
            }
        ],
        "canonical",
        overview=MeetingTreeOverview(title="Life and Ministry"),
    )
    output = BytesIO()
    Image.new("RGB", (640, 360), (24, 112, 196)).save(output, "JPEG")
    extractor = controller._dependencies.media_thumbnail_extractor
    extractor.results[MediaKind.IMAGE] = output.getvalue()
    adapter.refresh_catalog_synchronously()
    collection = controller.media_state.catalog.collections[0]
    node = collection.nodes[0]

    data = asyncio.run(adapter._load_thumbnail("meeting", collection.id, node.id))

    assert node.thumbnail_id is not None
    assert data is not None and data.startswith(b"\xff\xd8")
    assert extractor.requests == [(thumbnail_url, MediaKind.IMAGE)]
    assert controller._dependencies.meeting_thumbnail_store.exists(node.thumbnail_id)
    public_catalog = json.dumps(controller.media_state.catalog.to_dict())
    assert thumbnail_url not in public_catalog
    assert video_url not in public_catalog
    controller.stop()


def test_failed_meeting_artwork_keeps_the_original_video_placeholder(
    tmp_path: Path,
) -> None:
    controller, *_ = _controller(tmp_path, [])
    adapter = controller._media_adapter
    thumbnail_url = "https://media.example.test/private/video-thumb.jpg"
    controller._dependencies.meeting_tree_store.save(
        "mwb:2026-07-13:T:20260700",
        [
            {
                "id": "video-135",
                "type": "media",
                "title": "135. Seja sábio, meu filho",
                "media_type": "video",
                "thumbnail_url": thumbnail_url,
                "media_ref": {"mime_type": "video/mp4", "key_symbol": "sjjm"},
                "children": [],
            }
        ],
        "canonical",
        overview=MeetingTreeOverview(title="Life and Ministry"),
    )
    adapter.refresh_catalog_synchronously()
    collection = controller.media_state.catalog.collections[0]
    node = collection.nodes[0]

    data = asyncio.run(adapter._load_thumbnail("meeting", collection.id, node.id))

    assert controller._dependencies.media_thumbnail_extractor.requests == [
        (thumbnail_url, MediaKind.IMAGE)
    ]
    assert data == render_media_placeholder_thumbnail(MediaKind.VIDEO)
    assert node.thumbnail_id is not None
    assert not controller._dependencies.meeting_thumbnail_store.exists(node.thumbnail_id)
    controller.stop()


def test_session_command_is_revalidated_on_main_thread_before_effect(
    tmp_path: Path,
) -> None:
    controller, session, _playback_operations, media, _projection = _controller(tmp_path, [])
    adapter = controller._media_adapter
    session.state_type = "video"
    session.state = {"type": "video", "title": "First media"}
    session.session_id = 1
    media.session_id = 1
    media.is_playing = True
    adapter._refresh_playback()
    old_session_id = controller.media_state.playback.playback_session_id
    assert old_session_id is not None
    command = PauseCommand(str(uuid.uuid4()), old_session_id)
    decision = ProjectionCommandSession(controller.media_state).prepare(command)
    assert decision.should_execute is True

    session.state = {"type": "video", "title": "Replacement media"}
    session.session_id = 2
    media.session_id = 2
    error = adapter._execute_command(command)

    assert error is not None
    assert error.code is CommandErrorCode.PLAYBACK_STALE
    assert media.is_playing is True
    controller.stop()


def test_remote_resume_and_seek_respect_shared_auto_share_gate(tmp_path: Path) -> None:
    controller, session, playback, media, _projection = _controller(tmp_path, [])
    adapter = controller._media_adapter
    session.state_type = "video"
    session.state = {"type": "video", "title": "Prepared video"}
    media.is_paused = True
    media.duration = 30_000
    adapter._refresh_playback()
    session_id = controller.media_state.playback.playback_session_id
    assert session_id is not None

    playback.begin_auto_share_wait()
    resume = ResumeCommand(str(uuid.uuid4()), session_id)
    seek = SeekCommand(str(uuid.uuid4()), session_id, 15_000)
    try:
        resume_error = adapter._execute_command(resume)
        seek_error = adapter._execute_command(seek)
        assert resume_error is not None and resume_error.code is CommandErrorCode.BLOCKED
        assert seek_error is not None and seek_error.code is CommandErrorCode.BLOCKED
        assert media.is_paused
        assert media.position == 0
        assert not controller.media_state.playback.capabilities.can_resume
        assert not controller.media_state.playback.capabilities.can_seek

        playback.resolve_auto_share_wait(False)
        assert adapter._execute_command(resume) is None
        assert controller.media_state.playback.state is PlaybackState.PLAYING
    finally:
        controller.stop()


@pytest.mark.parametrize("ended", [False, True])
def test_remote_resume_restarts_a_prepared_announcement_with_audio(
    tmp_path: Path, ended: bool
) -> None:
    controller, session, playback, media, _projection = _controller(tmp_path, [])
    adapter = controller._media_adapter
    session.state_type = "video"
    session.state = {"type": "video", "title": "Prepared song"}
    playback.begin_announcement()
    media.position = 2_000 if ended else 3_500
    media.position_changed.emit(media.position)
    if ended:
        # The native decoder reports neither playing nor paused after EOF.
        media.is_ended = True
        assert playback.after_media_ended() is PlaybackEndAction.HOLD
    adapter._refresh_playback()
    session_id = controller.media_state.playback.playback_session_id
    assert session_id is not None

    try:
        assert controller.media_state.playback.state is PlaybackState.PAUSED
        assert controller.media_state.playback.capabilities.can_resume
        assert adapter._execute_command(ResumeCommand(str(uuid.uuid4()), session_id)) is None
        assert media.position == 0
        assert not media.audio_suppressed
        assert controller.media_state.playback.state is PlaybackState.PLAYING
    finally:
        controller.stop()


def test_remote_volume_updates_shared_playback_and_its_snapshot(tmp_path: Path) -> None:
    controller, session, playback, media, _projection = _controller(tmp_path, [])
    adapter = controller._media_adapter
    session.state_type = "video"
    session.state = {"type": "video", "title": "Current"}
    adapter._refresh_playback()
    session_id = controller.media_state.playback.playback_session_id
    assert session_id is not None

    try:
        assert adapter._execute_command(SetVolumeCommand(str(uuid.uuid4()), session_id, 34)) is None
        assert media.volume == playback.volume == 0.34
        assert controller.media_state.playback.volume == 34
        playback.toggle_mute()
        playback.toggle_mute()
        assert media.volume == 0.34
    finally:
        controller.stop()


def test_remote_navigation_reports_projection_failure(tmp_path: Path) -> None:
    controller, session, playback, _media, projection = _controller(tmp_path, [])
    adapter = controller._media_adapter
    session.state_type = "video"
    session.state = {"type": "video", "title": "Current"}
    playback.commit_queue(playback.new_queue([
        {"type": "video", "title": "Current"},
        {"type": "image", "title": "Unavailable"},
    ]))
    projection.navigation_result = ProjectionResult(ProjectionResultStatus.FAILED)
    adapter._refresh_playback()
    session_id = controller.media_state.playback.playback_session_id
    assert session_id is not None

    try:
        error = adapter._execute_command(NextCommand(str(uuid.uuid4()), session_id))
        assert error is not None and error.code is CommandErrorCode.UNAVAILABLE
        assert controller.media_state.playback.current_index == 0
        assert controller.media_state.playback.title == "Current"
    finally:
        controller.stop()


@pytest.mark.parametrize(("start", "command_type", "target"), [(0, PreviousCommand, 2), (2, NextCommand, 0)])
def test_remote_manual_navigation_wraps_an_explicit_shuffle(
    tmp_path: Path, monkeypatch, start, command_type, target,
) -> None:
    controller, session, playback, _media, projection = _controller(tmp_path, [])
    adapter = controller._media_adapter
    session.state_type = "video"
    session.state = {"type": "video", "title": "Current"}
    monkeypatch.setattr("solin.controllers.projection_playback_operations.random.randrange", lambda _: start)
    items = [{"title": str(index)} for index in range(3)]
    playback.commit_queue(playback.new_queue(items, ORDER_RANDOM, index=None))
    navigate = Mock(return_value=ProjectionResult(ProjectionResultStatus.ACCEPTED))
    monkeypatch.setattr(projection, "on_playlist_navigate", navigate)
    adapter._refresh_playback()
    snapshot = controller.media_state.playback
    assert snapshot.playback_session_id is not None
    command = command_type(str(uuid.uuid4()), snapshot.playback_session_id)

    try:
        assert snapshot.capabilities.can_previous and snapshot.capabilities.can_next
        assert adapter._execute_command(command) is None
        navigate.assert_called_once_with(target, notify=False)

        playback._protection.locked = True
        adapter._refresh_playback()
        capabilities = controller.media_state.playback.capabilities
        assert not capabilities.can_previous and not capabilities.can_next
        error = adapter._execute_command(command)
        assert error is not None and error.code is CommandErrorCode.BLOCKED
        navigate.assert_called_once()
    finally:
        controller.stop()


@pytest.mark.parametrize("error", [
    r"Could not open C:\Users\TestUser\secret.mp4",
    "media_playback_failed",
])
def test_playback_snapshot_sanitizes_private_titles_queue_and_errors(
    tmp_path: Path,
    error: str,
) -> None:
    controller, session, playback_operations, media, _projection = _controller(tmp_path, [])
    adapter = controller._media_adapter
    adapter._active = True
    session.state_type = "video"
    session.state = {
        "type": "video",
        "title": r"C:\Users\TestUser\private\meeting.mp4",
    }
    session.session_id = 4
    media.session_id = 8
    playback_operations.commit_queue(playback_operations.new_queue([
        {
            "id": r"C:\Private\media-1",
            "title": "https://private.invalid/media.mp4",
            "type": "video",
        }
    ]))
    adapter._on_media_error(error)
    playback = controller.media_state.playback
    encoded = json.dumps(playback.to_dict())

    assert playback.title == "Media"
    assert playback.queue[0].title == "Media"
    assert playback.error is not None
    assert playback.error.message == "The media could not be played."
    assert "Users" not in encoded
    assert "Private" not in encoded
    assert "private.invalid" not in encoded
    controller.stop()


def test_failed_server_stop_keeps_lifecycle_ownership(tmp_path: Path) -> None:
    controller, *_ = _controller(tmp_path, [])
    server = SimpleNamespace(
        is_running=True,
        stop=Mock(side_effect=[TimeoutError, None]),
        publish_profile=Mock(),
        revoke_all_sessions=Mock(return_value=None),
        revoke_session=Mock(return_value=None),
    )
    identity = object()
    controller._server = server  # type: ignore[assignment]
    controller._tls_identity = identity  # type: ignore[assignment]

    controller.stop()
    try:
        assert controller._server is server
        assert controller._tls_identity is identity
        controller.on_theme_changed()
        controller.revoke_sessions()
        controller.revoke_session("previous-profile")
        server.publish_profile.assert_not_called()
        server.revoke_all_sessions.assert_not_called()
        server.revoke_session.assert_not_called()
    finally:
        controller.stop()
    assert not controller.is_running


def test_tls_renewal_reloads_live_context_without_revoking_sessions_or_stopping_server(
    tmp_path: Path,
) -> None:
    store = TLSCertificateStore(tmp_path / "tls")
    previous = store.load_or_create("192.168.1.20")
    renewal_store = TLSCertificateStore(
        tmp_path / "tls",
        clock=lambda: previous.renew_at + timedelta(seconds=1),
    )
    renewed = renewal_store.load_or_create("192.168.1.20")
    controller, *_ = _controller(tmp_path, [])

    class _Server:
        is_running = True
        binding = SimpleNamespace(
            host="192.168.1.20",
            media_url="https://192.168.1.20:8765/remote/K7M4/media/",
            timer_url="https://192.168.1.20:8765/remote/K7M4/timer/",
            setup_url="https://192.168.1.20:8765/remote/K7M4/setup/",
        )

        def __init__(self) -> None:
            self.reloaded = []
            self.stop_called = False

        def reload_tls(self, identity) -> None:
            self.reloaded.append(identity)

        def stop(self) -> None:
            self.stop_called = True

    server = _Server()
    controller._server = server  # type: ignore[assignment]
    controller._tls_identity = previous
    controller._tls_store = SimpleNamespace(
        load_or_create=lambda _address: renewed,
    )

    controller._renew_tls()

    assert server.reloaded == [renewed]
    assert server.stop_called is False
    assert controller._server is server
    assert controller._tls_identity is renewed
    assert controller._media_sessions.generation == 0
    assert controller._timer_sessions.generation == 0

    controller._server = None
    controller._tls_identity = None
    controller.stop()


def test_failed_tls_hot_reload_keeps_running_identity_and_backs_off(tmp_path: Path) -> None:
    store = TLSCertificateStore(tmp_path / "tls")
    previous = store.load_or_create("192.168.1.20")
    renewal_store = TLSCertificateStore(
        tmp_path / "tls",
        clock=lambda: previous.renew_at + timedelta(seconds=1),
    )
    renewed = renewal_store.load_or_create("192.168.1.20")
    controller, *_ = _controller(tmp_path, [])

    class _Server:
        is_running = True
        binding = SimpleNamespace(
            host="192.168.1.20",
            media_url="https://192.168.1.20:8765/remote/K7M4/media/",
            timer_url="https://192.168.1.20:8765/remote/K7M4/timer/",
            setup_url="https://192.168.1.20:8765/remote/K7M4/setup/",
        )

        @staticmethod
        def reload_tls(_identity) -> None:
            raise RuntimeError("synthetic reload failure")

    server = _Server()
    controller._server = server  # type: ignore[assignment]
    controller._tls_identity = previous
    controller._tls_store = SimpleNamespace(
        load_or_create=lambda _address: renewed,
    )

    before = time.monotonic()
    controller._renew_tls()

    assert controller._server is server
    assert controller._tls_identity is previous
    assert controller._next_tls_renewal_attempt_at >= before + 299

    controller._server = None
    controller._tls_identity = None
    controller.stop()


def test_local_images_get_safe_on_demand_remote_thumbnails(tmp_path: Path) -> None:
    source = tmp_path / "private" / "photo.png"
    source.parent.mkdir()
    Image.new("RGBA", (1_200, 800), (34, 139, 230, 180)).save(source)
    playlist = {
        "id": "playlist-1",
        "name": "Images",
        "items": [
            {
                "id": "image-1",
                "title": "Photo",
                "type": "image",
                "url": str(source),
            }
        ],
    }
    controller, *_ = _controller(tmp_path, [playlist])
    adapter = controller._media_adapter
    adapter.refresh_catalog_synchronously()
    node = controller.media_state.catalog.collections[0].nodes[0]

    data = asyncio.run(adapter._load_thumbnail("playlist", "playlist-1", "image-1"))

    storage_id = thumbnail_storage_id("image-1", str(source))
    assert node.thumbnail_id == storage_id
    assert data is not None and data.startswith(b"\xff\xd8")
    assert controller._dependencies.playlist_thumbnail_store.exists(storage_id)
    assert str(source) not in json.dumps(controller.media_state.catalog.to_dict())
    controller.stop()


def test_local_video_and_audio_thumbnails_are_generated_and_cached_on_demand(
    tmp_path: Path,
) -> None:
    private = tmp_path / "private"
    private.mkdir()
    video = private / "clip.mp4"
    audio = private / "song.mp3"
    video.write_bytes(b"video")
    audio.write_bytes(b"audio")
    playlist = {
        "id": "playlist-1",
        "name": "Media",
        "items": [
            {"id": "video-1", "title": "Clip", "type": "video", "url": str(video)},
            {"id": "audio-1", "title": "Song", "type": "audio", "url": str(audio)},
        ],
    }
    controller, *_ = _controller(tmp_path, [playlist])
    adapter = controller._media_adapter
    extractor = controller._dependencies.media_thumbnail_extractor
    output = BytesIO()
    Image.new("RGB", (800, 450), (18, 110, 210)).save(output, "JPEG")
    extractor.results[MediaKind.VIDEO] = output.getvalue()
    adapter.refresh_catalog_synchronously()

    async def load() -> tuple[bytes | None, bytes | None]:
        return await asyncio.gather(
            adapter._load_thumbnail("playlist", "playlist-1", "video-1"),
            adapter._load_thumbnail("playlist", "playlist-1", "audio-1"),
        )

    video_data, audio_data = asyncio.run(load())
    nodes = controller.media_state.catalog.collections[0].nodes

    video_storage_id = thumbnail_storage_id("video-1", str(video))
    audio_storage_id = thumbnail_storage_id("audio-1", str(audio))
    assert [node.thumbnail_id for node in nodes] == [
        video_storage_id,
        audio_storage_id,
    ]
    assert video_data is not None and video_data.startswith(b"\xff\xd8")
    assert audio_data is not None and audio_data.startswith(b"\xff\xd8")
    assert extractor.requests == [
        (str(video), MediaKind.VIDEO),
        (str(audio), MediaKind.AUDIO),
    ]
    assert controller._dependencies.playlist_thumbnail_store.exists(video_storage_id)
    assert not controller._dependencies.playlist_thumbnail_store.exists(audio_storage_id)
    assert asyncio.run(adapter._load_thumbnail("playlist", "playlist-1", "audio-1")) == audio_data
    assert len(extractor.requests) == 2
    assert str(video) not in json.dumps(controller.media_state.catalog.to_dict())
    assert str(audio) not in json.dumps(controller.media_state.catalog.to_dict())
    controller.stop()


def test_concurrent_thumbnail_requests_share_one_media_extraction(tmp_path: Path) -> None:
    source = tmp_path / "private" / "clip.mp4"
    source.parent.mkdir()
    source.write_bytes(b"video")
    playlist = {
        "id": "playlist-1",
        "name": "Media",
        "items": [{"id": "video-1", "title": "Clip", "type": "video", "url": str(source)}],
    }
    controller, *_ = _controller(tmp_path, [playlist])
    adapter = controller._media_adapter
    extractor = controller._dependencies.media_thumbnail_extractor
    extractor.delay = 0.01
    adapter.refresh_catalog_synchronously()

    async def load() -> tuple[bytes | None, bytes | None]:
        return await asyncio.gather(
            adapter._load_thumbnail("playlist", "playlist-1", "video-1"),
            adapter._load_thumbnail("playlist", "playlist-1", "video-1"),
        )

    first, second = asyncio.run(load())

    assert first == second
    assert first is not None and first.startswith(b"\xff\xd8")
    assert extractor.requests == [(str(source), MediaKind.VIDEO)]
    controller.stop()


def test_cancelled_thumbnail_waiter_does_not_leak_completed_singleflight_task(
    tmp_path: Path,
) -> None:
    source = tmp_path / "private" / "clip.mp4"
    source.parent.mkdir()
    source.write_bytes(b"video")
    playlist = {
        "id": "playlist-1",
        "name": "Media",
        "items": [{"id": "video-1", "title": "Clip", "type": "video", "url": str(source)}],
    }
    controller, *_ = _controller(tmp_path, [playlist])
    adapter = controller._media_adapter
    controller._dependencies.media_thumbnail_extractor.delay = 0.01
    adapter.refresh_catalog_synchronously()

    async def cancel_waiter() -> None:
        pending = asyncio.create_task(
            adapter._load_thumbnail("playlist", "playlist-1", "video-1")
        )
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        await asyncio.sleep(0.03)

    asyncio.run(cancel_waiter())

    assert adapter._thumbnail_tasks == {}
    controller.stop()


def test_thumbnail_generation_does_not_cross_catalog_revision(tmp_path: Path) -> None:
    first = tmp_path / "private" / "first.mp4"
    second = tmp_path / "private" / "second.mp4"
    first.parent.mkdir()
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    playlist = {
        "id": "playlist-1",
        "name": "Media",
        "items": [{"id": "video-1", "title": "Clip", "type": "video", "url": str(first)}],
    }
    controller, *_ = _controller(tmp_path, [playlist])
    adapter = controller._media_adapter
    extractor = controller._dependencies.media_thumbnail_extractor
    output = BytesIO()
    Image.new("RGB", (320, 180), (18, 110, 210)).save(output, "JPEG")
    extractor.results[MediaKind.VIDEO] = output.getvalue()
    extractor.delay = 0.01
    adapter.refresh_catalog_synchronously()

    async def change_catalog_while_loading() -> bytes | None:
        pending = asyncio.create_task(
            adapter._load_thumbnail("playlist", "playlist-1", "video-1")
        )
        await asyncio.sleep(0)
        playlist["items"][0]["url"] = str(second)
        adapter.refresh_catalog_synchronously()
        return await pending

    assert asyncio.run(change_catalog_while_loading()) is None
    assert not controller._dependencies.playlist_thumbnail_store.exists("video-1")
    controller.stop()


def test_stored_remote_media_thumbnail_is_resolved_by_catalog_id_only(tmp_path: Path) -> None:
    private_url = "https://media.example.test/private/clip.mp4?token=secret"
    playlist = {
        "id": "playlist-1",
        "name": "Media",
        "items": [{"id": "video-1", "title": "Clip", "type": "video", "url": private_url}],
    }
    controller, *_ = _controller(tmp_path, [playlist])
    adapter = controller._media_adapter
    adapter.refresh_catalog_synchronously()
    node = controller.media_state.catalog.collections[0].nodes[0]

    data = asyncio.run(adapter._load_thumbnail("playlist", "playlist-1", "video-1"))

    storage_id = thumbnail_storage_id("video-1", private_url)
    assert node.thumbnail_id == storage_id
    assert data is not None and data.startswith(b"\xff\xd8")
    assert controller._dependencies.media_thumbnail_extractor.requests == [
        (private_url, MediaKind.VIDEO)
    ]
    assert private_url not in json.dumps(controller.media_state.catalog.to_dict())
    controller.stop()
