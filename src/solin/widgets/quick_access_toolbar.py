"""QML-backed quick access toolbar."""

from __future__ import annotations

import sys
from functools import lru_cache
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QRect,
    QPropertyAnimation,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QBitmap, QColor, QPainter, QRegion
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import QApplication, QWidget

from solin.core.integrations.automation.auto_key_actions import (
    EVENT_ZOOM_AFTER_MEETING,
    EVENT_ZOOM_BEFORE_MEETING,
)
from solin.core.integrations.automation.settings import AutoKeySettingsStore, OBSSettingsStore
from solin.core.foundation.settings_store import ProfileAppSettingsStore
from solin.core.remote_control.runtime_status import RemoteControlRuntimeStatus
from solin.core.remote_control.security import RemoteScope, RemoteSessionInfo
from solin.ui.helpers import begin_qml_pointer_cursor, end_qml_pointer_cursor
from solin.ui.macos_layer import apply_corner_radius
from solin.ui.background_song_status import translate_background_song_status
from solin.styles.theme import PALETTE
from solin.ui.themed_tooltip import hide_themed_tooltip, show_themed_tooltip
from solin.ui.qml.host import apply_qml_theme, configure_qml_host
from solin.ui.qml.loader import QML_SHELL_MODULE_URI
from solin.ui.qml.quick_toolbar import (
    QUICK_TOOLBAR_ICON_SVGS,
    QuickToolbarBridge,
)
from solin.ui.qml.svg_icons import SvgIconProvider
from solin.ui.incremental_load import IncrementalLoadHandle
from solin.ui.popup_hover import PopupHoverController
from solin.widgets.background_song_popup import BackgroundSongPopup
from solin.widgets.common.toolbar_panel import ToolbarPanel

if TYPE_CHECKING:
    from solin.controllers.program_recording_controller import ProgramRecordingController
    from solin.controllers.scene_runtime_controller import SceneRuntimeController
    from solin.controllers.timer_hand_alert_controller import TimerHandAlertController


# Quick-Access Toolbar (floating, bottom-center)

_QAT_H = 40
_QAT_MARGIN_B = 16
_QAT_ANIM_MS = 250
_QAT_BAR_H = 48
_QAT_MINI_W = 26
_QAT_MINI_H = 30
# The QQuickWidget is fixed-width; QML handles the actual pill width.
_QAT_MAX_W = 280

# Pill / mini corner radii used for the native macOS layer clip (see below).
_QAT_PILL_RADIUS = 20
_QAT_MINI_RADIUS = 8

# macOS composites the QQuickWidget's transparent pixels as opaque black, so on
# macOS the toolbar runs in "solid mode": the widget is sized to its content and
# the pill fills it opaquely (no transparent pixels → no black box). Rounded
# corners are recovered by clipping the native layer. Windows keeps the proven
# fixed-size + translucent + mask path untouched.
_MAC = sys.platform == "darwin"
_LINUX = sys.platform.startswith("linux")
_WINDOWS = sys.platform.startswith("win")


@lru_cache(maxsize=8)
def _rounded_region(width: int, height: int, radius: int) -> QRegion:
    """A rounded-rect ``QRegion`` for masking the pill's corners.

    On Linux the QQuickWidget composites its transparent corner pixels as opaque
    black (the alpha the pill relies on does not reach the widget backing on every
    GPU/compositor), so a plain rectangular mask leaves black corners. Clipping the
    widget to a rounded region removes those corner pixels from the paint area
    entirely, so the content behind shows through regardless of alpha support.
    """
    bitmap = QBitmap(width, height)
    bitmap.fill(Qt.GlobalColor.color0)  # 0 = outside the region
    painter = QPainter(bitmap)
    painter.setPen(Qt.GlobalColor.color1)
    painter.setBrush(Qt.GlobalColor.color1)  # 1 = inside the region
    painter.drawRoundedRect(0, 0, width, height, radius, radius)
    painter.end()
    return QRegion(bitmap)


def _icon_hex(color: str) -> str:
    return color.lstrip("#")


def _configure_toolbar_surface(
    surface: QQuickWidget,
    bridge: QuickToolbarBridge,
    *,
    defer_load: bool = False,
):
    """Configure one rendering surface for the shared toolbar state."""
    surface.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    surface.setAttribute(Qt.WidgetAttribute.WA_AlwaysStackOnTop, True)
    surface.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
    surface.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
    surface.setStyleSheet("background: transparent;")
    if _MAC:
        surface.resize(_QAT_MAX_W, _QAT_H)
    else:
        surface.setFixedSize(_QAT_MAX_W, _QAT_H)

    return configure_qml_host(
        surface,
        type_name="QuickAccessToolbar",
        module_uri=QML_SHELL_MODULE_URI,
        clear_color=QColor(0, 0, 0, 0),
        image_providers={
            "icons": SvgIconProvider(
                QUICK_TOOLBAR_ICON_SVGS,
                default_icon="monitor",
            )
        },
        context_properties={"bridge": bridge},
        mouse_tracking=True,
        defer_load=defer_load,
    )


class _LinuxBrowserToolbarSurface(QQuickWidget):
    """Stable native surface used only while WebKitGTK is visible."""

    def __init__(self, bridge: QuickToolbarBridge, parent_window: QWidget) -> None:
        super().__init__(None)
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setParent(parent_window, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        _configure_toolbar_surface(self, bridge)
        self.hide()


def _dispose_browser_toolbar_surface(surface: QQuickWidget) -> None:
    """Release the second QML root before its shared bridge is destroyed."""
    try:
        surface.hide()
        surface.setSource(QUrl())
        surface.deleteLater()
    except RuntimeError:
        pass


class QuickAccessToolbar(QQuickWidget):
    """
    Floating toolbar centered at the bottom of the content area.

    Rendered in QML for proper GPU-composited alpha transparency — the pill
    always keeps its rounded corners, even over browser/web-engine content
    (no black-corner artefacts).

    Expanded: centered pill with monitor + OBS buttons + minimize chevron.
    Minimized: a small tab pinned to the right edge with a left-arrow to expand.
    """

    monitor_clicked = Signal(object)
    obs_scene_change = Signal(str)
    obs_return_scene_change = Signal(str)
    obs_stream_requested = Signal()
    remote_session_disconnect_requested = Signal(str)
    remote_sessions_disconnect_all_requested = Signal()
    zoom_before_meeting_requested = Signal()
    hosted_meeting_requested = Signal()
    zoom_meeting_start_requested = Signal()
    zoom_after_meeting_requested = Signal()
    zoom_background_song_link_toggled = Signal(bool)

    def __init__(
        self,
        obs_service,
        zoom_service,
        parent=None,
        *,
        obs_settings: OBSSettingsStore,
        auto_key_settings: AutoKeySettingsStore,
        app_settings: ProfileAppSettingsStore,
        background_song_service=None,
        scene_runtime: SceneRuntimeController | None = None,
        program_recording: ProgramRecordingController | None = None,
        timer_hand_alert: TimerHandAlertController | None = None,
    ):
        super().__init__(parent)
        self._obs = obs_service
        self._zoom = zoom_service
        self._obs_settings = obs_settings
        self._auto_key_settings = auto_key_settings
        self._background_song = background_song_service
        self._scene_runtime = scene_runtime
        self._program_recording = program_recording
        self._timer_hand_alert = timer_hand_alert
        self._minimized = False
        self._obs_connected = False
        self._screen_count = 0
        self._zoom_connected = bool(zoom_service and zoom_service.is_connected)
        self._zoom_enabled = bool(zoom_service and zoom_service.is_enabled)
        self._remote_enabled = False
        self._remote_running = False
        self._remote_media_active = False
        self._remote_timer_active = False
        self._remote_timer_viewers = 0
        self._remote_runtime_message = ""
        self._remote_sessions: tuple[RemoteSessionInfo, ...] = ()
        self._zoom_song_link = (False, False)
        self._obs_current_scene = ""
        self._obs_scenes: list[str] = []
        self._obs_stream_available = False
        self._obs_stream_active = False
        self._qml_pointer_depth = 0
        self._anchor_parent = parent
        self._anchor_window = parent.window() if parent is not None else None
        self._browser_overlay_mode = False
        self._browser_surface_should_be_visible = False
        self._projection_overlay_active = False
        self._browser_surface: _LinuxBrowserToolbarSurface | None = None
        self._browser_monitor_btn: QWidget | None = None
        self._reposition_pending = False

        # ── QQuickWidget setup: transparent, always on top ────────────────
        #
        # CRITICAL: the widget is created at a FIXED size (_QAT_MAX_W × _QAT_H)
        # and is NEVER resized afterwards.  Calling setGeometry() with a
        # different width on Windows forces Qt to rebuild the OpenGL backing
        # surface, which drops the alpha-buffer — the classic "black corners"
        # artefact over web-engine / QML content behind the toolbar.
        #
        # Instead, position changes use move() only, and the visible pill
        # width is driven entirely by QML layout.
        #
        self.installEventFilter(self)

        # ── Bridge (Python ↔ QML) ─────────────────────────────────────────
        self._bridge = QuickToolbarBridge(self)
        self._bridge.monitorClicked.connect(
            lambda: self.monitor_clicked.emit(self._active_monitor_button())
        )
        self._bridge.backgroundSongClicked.connect(self._on_background_song_clicked)
        self._bridge.obsClicked.connect(self._on_obs_clicked)
        self._bridge.scenesClicked.connect(self._on_solin_scenes_clicked)
        self._bridge.zoomClicked.connect(self._on_zoom_clicked)
        self._bridge.remoteControlClicked.connect(self._on_remote_control_clicked)
        self._bridge.minimizeToggled.connect(self._toggle_minimize)
        self._bridge.pointerEntered.connect(self._begin_qml_pointer_cursor)
        self._bridge.pointerExited.connect(self._end_qml_pointer_cursor)
        self._bridge.tooltipRequested.connect(self._show_native_tooltip)
        self._bridge.tooltipHidden.connect(hide_themed_tooltip)

        self._app_settings = app_settings
        self._popup_hover = PopupHoverController(self, app_settings, self._active_surface)
        self._popup_hover.register(
            "obs",
            self._on_obs_clicked,
            lambda: (
                self._can_open_panel_on_hover()
                and self._obs_connected
                and self._obs is not None
                and self._obs.is_connected
            ),
        )
        self._popup_hover.register(
            "scenes",
            self._on_solin_scenes_clicked,
            lambda: self._can_open_panel_on_hover() and bool(self._bridge.scenesVisible),
        )
        self._bridge.popupHoverRequested.connect(self._popup_hover.enter)
        self._bridge.popupHoverCancelled.connect(self._popup_hover.cancel)
        self._popup_hover.opening.connect(self._bridge.popupOpening)

        if _MAC:
            self._bridge.set_solid_mode(True)

        from solin.bootstrap.startup_timeline import startup_timeline

        startup = startup_timeline()
        startup.mark("quick_toolbar_bridge_constructed")

        # ── QML engine: image provider + context ──────────────────────────
        self.qml_load_handle = _configure_toolbar_surface(
            self,
            self._bridge,
            defer_load=True,
        )
        startup.mark("quick_toolbar_qml_constructed")

        # ── Monitor-button proxy (anchor for popup positioning) ───────────
        self._monitor_btn = QWidget(self)
        self._monitor_btn.setFixedSize(30, 30)
        self._monitor_btn.move(6, (_QAT_H - 30) // 2)
        self._monitor_btn.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._monitor_btn.setStyleSheet("background: transparent; border: none;")

        # Pill proxy — the QQuickWidget itself is the pill, so popups that
        # call show_above(self._pill) will centre above the toolbar.
        self._pill = self

        # ── Background Song Popup ────────────────────────────────────────
        self._background_song_panel = (
            BackgroundSongPopup(background_song_service, self, defer_build=True)
            if background_song_service is not None
            else None
        )
        self.preparation_handle = (
            self._background_song_panel.preparation_handle
            if self._background_song_panel is not None
            else IncrementalLoadHandle((), self)
        )
        startup.mark("quick_toolbar_background_popup_constructed")
        if self._background_song is not None:
            self._background_song.enabled_changed.connect(
                lambda _enabled: self._sync_background_song_state()
            )
            self._background_song.playback_changed.connect(
                lambda _playing: self._sync_background_song_state()
            )
            self._background_song.current_song_changed.connect(
                lambda _title: self._sync_background_song_state()
            )
            self._background_song.status_changed.connect(
                lambda _status: self._sync_background_song_state()
            )
            QTimer.singleShot(0, self._sync_background_song_state)

        # ── Zoom Panel (native QWidget popup) ─────────────────────────────
        self._zoom_panel = None
        self._hosted_meeting_mode = False
        self._hosted_meeting_live = False
        if timer_hand_alert is not None:
            timer_hand_alert.controls_changed.connect(self._sync_zoom_timer_controls)
        self._bridge.set_zoom_visible(self._zoom_enabled)
        if self._zoom is not None:
            self._zoom.enabled_changed.connect(self.set_zoom_enabled)
            self._zoom.busy_changed.connect(self._on_zoom_busy)

        # ── OBS Scene Popup ───────────────────────────────────────────────
        self._scene_popup = None

        # ── Solin Scene Popup ─────────────────────────────────────────────
        self._solin_scene_popup = None
        self._bridge.set_scenes_visible(self._scene_runtime is not None)
        self._bridge.set_scenes_recording(
            self._program_recording.busy if self._program_recording is not None else False
        )
        if self._program_recording is not None:
            self._program_recording.busy_changed.connect(self._sync_program_recording_state)
        if self._scene_runtime is not None:
            self._scene_runtime.engine_ready_changed.connect(
                lambda _ready: self._sync_solin_scene_state()
            )
            self._scene_runtime.applied_scenes_changed.connect(
                lambda _scenes: self._sync_solin_scene_state()
            )
            self._sync_solin_scene_state()

        self._remote_sessions_popup = None
        self.auxiliary_preparation_handle = IncrementalLoadHandle(
            (
                self._ensure_zoom_panel,
                self._ensure_scene_popup,
                self._ensure_solin_scene_popup,
                self._ensure_remote_sessions_popup,
            ),
            self,
        )

        # ── Slide animation ───────────────────────────────────────────────
        # Windows animates position only (fixed-size widget). macOS animates
        # the full geometry because the widget is content-sized in solid mode.
        anim_prop = b"geometry" if _MAC else b"pos"
        self._slide_anim = QPropertyAnimation(self, anim_prop)
        self._slide_anim.setDuration(_QAT_ANIM_MS)
        self._slide_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        if self._anchor_parent is not None:
            self._anchor_parent.installEventFilter(self)
        if self._anchor_window is not None and self._anchor_window is not self._anchor_parent:
            self._anchor_window.installEventFilter(self)

    def _begin_qml_pointer_cursor(self):
        self._qml_pointer_depth += 1
        begin_qml_pointer_cursor(self)

    def _end_qml_pointer_cursor(self):
        self._qml_pointer_depth = max(0, self._qml_pointer_depth - 1)
        if self._qml_pointer_depth == 0:
            end_qml_pointer_cursor(self)

    def _reset_qml_pointer_cursor(self):
        self._popup_hover.cancel()
        self._qml_pointer_depth = 0
        end_qml_pointer_cursor(self)
        hide_themed_tooltip()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj in (self, self._browser_surface) and event.type() == QEvent.Type.Leave:
            self._reset_qml_pointer_cursor()
        if obj in (self._anchor_parent, self._anchor_window) and event.type() in (
            QEvent.Type.Move,
            QEvent.Type.Resize,
            QEvent.Type.Show,
            QEvent.Type.WindowStateChange,
            QEvent.Type.LayoutRequest,
        ):
            self._schedule_reposition()
        return super().eventFilter(obj, event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._apply_mac_corners()

    def _apply_mac_corners(self) -> None:
        """macOS: clip the opaque solid-mode pill to rounded corners natively.

        No-op/safe off macOS. If the native layer can't be reached it silently
        falls back to the guaranteed square rectangle. Deferred once so it runs
        after any pending resize has settled the layer bounds.
        """
        if not _MAC:
            return
        radius = _QAT_MINI_RADIUS if self._minimized else _QAT_PILL_RADIUS
        apply_corner_radius(self, radius)
        QTimer.singleShot(0, self, lambda: apply_corner_radius(self, radius))

    def _show_native_tooltip(
        self,
        text: str,
        x: float,
        y: float,
        width: float,
        height: float,
    ) -> None:
        if not text or QApplication.activePopupWidget() is not None:
            hide_themed_tooltip()
            return

        rect = QRect(round(x), round(y), round(width), round(height))
        surface = self._active_surface()
        anchor = QRect(surface.mapToGlobal(rect.topLeft()), rect.size())
        show_themed_tooltip(anchor, text, screen=surface.screen())

    def _ensure_zoom_panel(self):
        if self._zoom_panel is not None:
            return self._zoom_panel
        from solin.widgets.zoom_panel import ZoomPanel

        raised_hands_available = bool(self._zoom and self._zoom.raised_hands_available)
        alert = self._timer_hand_alert
        panel = ZoomPanel(
            self,
            raised_hands_available=raised_hands_available,
            hand_demo_available=alert is not None and alert.demo_available,
        )
        if self._zoom:
            panel.cancel_requested.connect(self._zoom.cancel)
            panel.set_busy(self._zoom.is_busy)
            self._zoom.mute_during_playback_changed.connect(panel.set_mute_during_playback)
            panel.mute_during_playback_toggled.connect(self._zoom.set_mute_during_playback)
            panel.set_mute_during_playback(self._zoom.mute_during_playback)
            if raised_hands_available:
                self._zoom.raised_hands_changed.connect(panel.set_raised_hands_snapshot)
                self._zoom.participant_action_finished.connect(panel.set_participant_action_result)
                panel.raised_hands_toggled.connect(self._on_zoom_hands_toggled)
                panel.participant_action_requested.connect(self._on_zoom_participant_action)
                panel.set_raised_hands_snapshot(self._zoom.raised_hands_snapshot)
        panel.before_meeting_requested.connect(self.zoom_before_meeting_requested)
        panel.meeting_start_requested.connect(self.zoom_meeting_start_requested)
        panel.after_meeting_requested.connect(self.zoom_after_meeting_requested)
        panel.background_song_link_toggled.connect(self.zoom_background_song_link_toggled)
        panel.set_connected(self._zoom_connected)
        panel.set_background_song_link(*self._zoom_song_link)
        self._zoom_panel = panel
        if alert is not None and raised_hands_available:
            panel.timer_integration_toggled.connect(alert.set_integrated)
            panel.manual_hand_toggled.connect(alert.set_manual)
            if alert.demo_available:
                panel.raised_hands_demo_toggled.connect(alert.set_demo)
                alert.demo_changed.connect(panel.set_raised_hands_demo)
                panel.set_raised_hands_demo(alert.demo_snapshot)
            self._sync_zoom_timer_controls()
        return panel

    def _sync_zoom_timer_controls(self) -> None:
        alert = self._timer_hand_alert
        if alert is not None and self._zoom_panel is not None:
            self._zoom_panel.set_timer_hand_controls(
                available=alert.available and bool(self._zoom and self._zoom.raised_hands_available),
                integrated=alert.integrated,
                manual=alert.manual,
            )

    def _ensure_scene_popup(self):
        if self._scene_popup is not None:
            return self._scene_popup
        from solin.widgets.obs_scene_popup import OBSScenePopup

        popup = OBSScenePopup(self)
        self._popup_hover.bind_button("obs", popup.hover_button)
        popup.scene_change_requested.connect(self.obs_scene_change)
        popup.return_scene_requested.connect(self.obs_return_scene_change)
        popup.stream_requested.connect(self.obs_stream_requested)
        popup.set_obs_service(self._obs)
        popup.set_stream_available(self._obs_stream_available)
        popup.set_stream_active(self._obs_stream_active)
        self._scene_popup = popup
        return popup

    def _ensure_solin_scene_popup(self):
        if self._solin_scene_popup is not None:
            return self._solin_scene_popup
        if self._scene_runtime is None:
            return None
        from solin.widgets.scenes.control_popup import SceneControlPopup

        popup = SceneControlPopup(
            self._scene_runtime,
            self,
            recording=self._program_recording,
            window_geometry=self._app_settings,
        )
        popup.projection_controls_button.setChecked(
            self._app_settings.scenes_panel_projection_controls_visible()
        )
        popup.projection_controls_button.toggled.connect(
            self._on_scene_projection_controls_toggled
        )
        self._popup_hover.bind_button("scenes", popup.hover_button)
        popup.dock_button.toggled.connect(self._on_scene_panel_dock_toggled)
        self._solin_scene_popup = popup
        return popup

    def _on_scene_projection_controls_toggled(self, visible: bool) -> None:
        self._app_settings.set_scenes_panel_projection_controls_visible(visible)

    def _on_scene_panel_dock_toggled(self, docked: bool) -> None:
        # Persist the attach preference so the panel comes back attached. The
        # button reverts itself when no host can take it, so this records the
        # state that actually took effect.
        self._app_settings.set_scenes_panel_docked(bool(docked))
        self._sync_solin_scene_state()

    def restore_docked_scene_panel(self) -> None:
        """Re-attach the scenes panel if it was docked when Solin last closed.

        Called once the main window's content is installed, so the dock strip can
        be created without tripping the window's "content installed once" guard.
        """
        if not self._app_settings.scenes_panel_docked():
            return
        popup = self._ensure_solin_scene_popup()
        if popup is not None:
            popup.dock_button.setChecked(True)

    def _ensure_remote_sessions_popup(self):
        if self._remote_sessions_popup is not None:
            return self._remote_sessions_popup
        from solin.widgets.remote_sessions_popup import RemoteSessionsPopup

        popup = RemoteSessionsPopup(self)
        popup.disconnect_requested.connect(self.remote_session_disconnect_requested)
        popup.disconnect_all_requested.connect(
            self.remote_sessions_disconnect_all_requested
        )
        popup.set_runtime_state(
            self._remote_enabled,
            self._remote_running,
            self._remote_runtime_message,
            media_active=self._remote_media_active,
            timer_active=self._remote_timer_active,
        )
        popup.set_public_viewers(self._remote_timer_viewers)
        popup.set_sessions(self._remote_sessions)
        self._remote_sessions_popup = popup
        return popup

    # ── Public API (identical to the old QWidget version) ─────────────────

    def set_screen_count(self, n: int):
        self._screen_count = n
        color = PALETTE.text_secondary if n > 0 else PALETTE.text_muted
        self._bridge.set_monitor_icon_color(_icon_hex(color))

    def set_obs_connected(self, connected: bool):
        self._obs_connected = connected
        self._bridge.set_obs_visible(connected)
        self._bridge.set_obs_dot_visible(connected)
        if connected:
            self._bridge.set_obs_icon_color(_icon_hex(PALETTE.text_muted))
        self._update_separator()
        self._reposition()

    def set_zoom_connected(self, connected: bool):
        self._zoom_connected = connected
        if self._zoom_panel is not None:
            self._zoom_panel.set_connected(connected)
        if not getattr(self, "_hosted_meeting_mode", False):
            self._bridge.set_zoom_icon_color(_icon_hex(PALETTE.accent if connected else PALETTE.text_muted))
        self._update_separator()
        self._reposition()

    def set_hosted_meeting(self, mode: bool, live: bool) -> None:
        """With Solin hosting the meeting, the meeting button opens the Live meeting console."""
        self._hosted_meeting_mode = bool(mode)
        self._hosted_meeting_live = bool(live)
        self._bridge.set_zoom_visible(self._zoom_enabled or self._hosted_meeting_mode)
        if self._hosted_meeting_mode:
            color = PALETTE.accent if self._hosted_meeting_live else PALETTE.text_muted
            self._bridge.set_zoom_icon_color(_icon_hex(color))
        else:
            self._bridge.set_zoom_icon_color(_icon_hex(PALETTE.accent if self._zoom_connected else PALETTE.text_muted))
        self._update_separator()
        self.reposition()

    def set_zoom_enabled(self, enabled: bool) -> None:
        self._zoom_enabled = enabled
        self._bridge.set_zoom_visible(enabled or getattr(self, "_hosted_meeting_mode", False))
        if not enabled:
            if self._zoom_panel is not None:
                self._zoom_panel.close()
            if self._timer_hand_alert is not None:
                self._timer_hand_alert.set_demo(False)
        self._update_separator()
        self.reposition()

    def set_zoom_song_link(self, available: bool, linked: bool) -> None:
        self._zoom_song_link = (available, linked)
        if self._zoom_panel is not None:
            self._zoom_panel.set_background_song_link(available, linked)

    def _on_zoom_busy(self, busy: bool) -> None:
        if self._zoom_panel is not None:
            self._zoom_panel.set_busy(busy)

    def _on_zoom_hands_toggled(self, enabled: bool) -> None:
        if not self._zoom.set_raised_hands_monitoring(enabled):
            self._zoom_panel.set_raised_hands_snapshot(self._zoom.raised_hands_snapshot)

    def _on_zoom_participant_action(self, action, reference: str) -> None:
        if not self._zoom.request_participant_action(action, reference):
            self._zoom_panel.reject_participant_action()

    @Slot(object)
    def set_remote_control_status(self, runtime: RemoteControlRuntimeStatus) -> None:
        self._remote_enabled = runtime.enabled
        self._remote_running = runtime.running
        self._remote_media_active = runtime.media_running
        self._remote_timer_active = runtime.timer_running
        self._remote_runtime_message = runtime.message
        self._bridge.set_remote_control_visible(self._remote_enabled)
        if self._remote_sessions_popup is not None:
            self._remote_sessions_popup.set_runtime_state(
                self._remote_enabled,
                self._remote_running,
                self._remote_runtime_message,
                media_active=self._remote_media_active,
                timer_active=self._remote_timer_active,
            )
        if (
            not self._remote_enabled
            and self._remote_sessions_popup is not None
            and self._remote_sessions_popup.isVisible()
        ):
            self._remote_sessions_popup.close()
        self._sync_remote_control_state()
        self._reposition()

    def set_remote_public_viewers(self, counts: object) -> None:
        timer_viewers = 0
        if isinstance(counts, dict):
            timer_viewers = int(counts.get(RemoteScope.TIMER, 0) or 0)
        self._remote_timer_viewers = max(0, timer_viewers)
        if self._remote_sessions_popup is not None:
            self._remote_sessions_popup.set_public_viewers(self._remote_timer_viewers)
        self._sync_remote_control_state()

    def set_remote_sessions(self, sessions: object) -> None:
        self._remote_sessions = (
            tuple(session for session in sessions if isinstance(session, RemoteSessionInfo))
            if isinstance(sessions, (tuple, list))
            else ()
        )
        if self._remote_sessions_popup is not None:
            self._remote_sessions_popup.set_sessions(self._remote_sessions)
        self._sync_remote_control_state()

    def set_remote_session_revocation_result(
        self,
        management_id: str,
        succeeded: bool,
    ) -> None:
        if self._remote_sessions_popup is not None:
            self._remote_sessions_popup.set_revocation_result(
                management_id,
                succeeded,
            )

    def _sync_remote_control_state(self) -> None:
        session_count = len(self._remote_sessions)
        connected = (
            any(
                int(getattr(session, "connected_socket_count", 0) or 0) > 0
                for session in self._remote_sessions
            )
            or self._remote_timer_viewers > 0
        )
        color = (
            PALETTE.accent
            if connected
            else PALETTE.text_secondary
            if session_count
            else PALETTE.text_muted
        )
        self._bridge.set_remote_control_icon_color(_icon_hex(color))
        self._bridge.set_remote_control_badge(str(session_count) if session_count else "")
        self._bridge.set_remote_control_warning(self._remote_enabled and not self._remote_running)
        if not self._remote_running:
            tooltip = self.tr("Remote control unavailable")
        elif session_count:
            tooltip = self.tr(
                "Remote control · %n signed-in device(s)",
                "",
                session_count,
            )
        elif self._remote_timer_viewers > 0:
            tooltip = self.tr(
                "Remote control · %n fullscreen viewer(s)",
                "",
                self._remote_timer_viewers,
            )
        else:
            tooltip = self.tr("Remote control · no signed-in devices")
        self._bridge.set_remote_control_tooltip(tooltip)

    def _sync_background_song_state(self):
        service = self._background_song
        visible = bool(service is not None and service.is_enabled)
        self._bridge.set_background_song_visible(visible)
        if not visible:
            self._bridge.set_background_song_icon_color(_icon_hex(PALETTE.text_dim))
            self._bridge.set_background_song_tooltip(self.tr("Background Song"))
            if self._background_song_panel and self._background_song_panel.isVisible():
                self._background_song_panel.close()
        else:
            self._bridge.set_background_song_icon_color(
                _icon_hex(PALETTE.accent if service.is_playing else PALETTE.text_muted)
            )
            status_text = translate_background_song_status(service.status)
            tooltip = service.current_title or status_text or self.tr("Background Song")
            self._bridge.set_background_song_tooltip(tooltip)
        self._reposition()

    def _sync_solin_scene_state(self) -> None:
        controller = self._scene_runtime
        if controller is None:
            self._bridge.set_scenes_visible(False)
            return
        self._bridge.set_scenes_visible(
            self._solin_scene_popup is None or not self._solin_scene_popup.docked
        )
        if controller.engine_ready:
            color = PALETTE.accent
            tooltip = self.tr("Solin scenes · engine ready")
        elif controller.engine_configured:
            color = PALETTE.warning_text
            tooltip = self.tr("Solin scenes · engine starting")
        else:
            color = PALETTE.text_muted
            tooltip = self.tr("Solin scenes · engine unavailable")
        self._bridge.set_scenes_icon_color(_icon_hex(color))
        self._bridge.set_scenes_tooltip(tooltip)
        self._update_separator()
        self._reposition()

    def _sync_program_recording_state(self, busy: bool) -> None:
        self._bridge.set_scenes_recording(bool(busy))

    def set_obs_current_scene(self, scene_name: str):
        self._obs_current_scene = str(scene_name or "")
        if scene_name:
            self._bridge.set_obs_tooltip(f"OBS: {scene_name}")
        if (
            self._scene_popup is not None
            and self._scene_popup.isVisible()
            and self._obs
            and self._obs.is_connected
        ):
            scenes = self._obs.scenes
            idle_scene = self._obs_settings.default_scene()
            media_scene = self._obs_settings.media_window_scene()
            self._scene_popup.populate(scenes, scene_name or "", idle_scene, media_scene)

    def set_obs_scenes(self, scenes: list[str]):
        """Refresh the scene popup when the scene list changes."""
        self._obs_scenes = list(scenes)
        if (
            self._scene_popup is not None
            and self._scene_popup.isVisible()
            and self._obs
            and self._obs.is_connected
        ):
            current = self._obs.current_scene or ""
            idle_scene = self._obs_settings.default_scene()
            media_scene = self._obs_settings.media_window_scene()
            self._scene_popup.populate(scenes, current, idle_scene, media_scene)

    def set_obs_stream_available(self, available: bool):
        self._obs_stream_available = bool(available)
        if self._scene_popup is not None:
            self._scene_popup.set_stream_available(available)

    def set_obs_stream_active(self, active: bool):
        self._obs_stream_active = bool(active)
        if self._scene_popup is not None:
            self._scene_popup.set_stream_active(active)

    def reposition(self):
        self._reposition()

    def apply_theme(self) -> None:
        hide_themed_tooltip()
        apply_qml_theme(self, clear_color=QColor(0, 0, 0, 0))
        if self._browser_surface is not None:
            apply_qml_theme(
                self._browser_surface,
                clear_color=QColor(0, 0, 0, 0),
            )
        self.set_screen_count(self._screen_count)
        if self._obs_connected:
            self.set_obs_connected(True)
        self.set_zoom_connected(self._zoom_connected)
        if self._background_song_panel is not None:
            self._background_song_panel.apply_theme()
        if self._zoom_panel is not None:
            self._zoom_panel.apply_theme()
        if self._scene_popup is not None:
            self._scene_popup.apply_theme()
        if self._solin_scene_popup is not None:
            self._solin_scene_popup.apply_theme()
        if self._remote_sessions_popup is not None:
            self._remote_sessions_popup.apply_theme()
        self._sync_background_song_state()
        self._sync_solin_scene_state()
        self._sync_remote_control_state()
        self._bridge.stateChanged.emit()

    def set_browser_rect_mode(self, enabled: bool):
        # Windows only: when the native webview is visible, transparent QML
        # pixels composite as black (the DWM can't blend them against a foreign
        # native surface). Switching to a flat rectangle hides the artefact.
        #
        # macOS doesn't need this: solid mode uses CALayer.cornerRadius so the
        # compositor clips an opaque surface — no transparent pixels exist,
        # so the corners reveal whatever is behind (including the native webview)
        # cleanly. There is no Windows equivalent with antialiased corners:
        # SetWindowRgn clips are 1-bit (aliased), and DWM rounding only applies
        # to top-level windows. So browserRectMode intentionally stays
        # Windows-only and is the correct solution for that platform.
        self._bridge.set_browser_rect_mode(bool(enabled) and _WINDOWS)

    def set_browser_overlay_mode(self, enabled: bool) -> None:
        """Use a transient native toolbar only above WebKitGTK on Linux."""
        if not _LINUX:
            return
        overlay_mode = bool(enabled)
        if overlay_mode == self._browser_overlay_mode:
            self._schedule_reposition()
            return

        self._slide_anim.stop()
        browser_surface = self._ensure_browser_surface() if overlay_mode else self._browser_surface
        if browser_surface is None:
            return

        if overlay_mode:
            self._browser_surface_should_be_visible = not self.isHidden()
            self.hide()
            self._browser_overlay_mode = True
            if self._browser_surface_should_be_visible and not self._projection_overlay_active:
                self._ensure_transient_parent()
                browser_surface.show()
                self._ensure_transient_parent()
        else:
            browser_surface.hide()
            self._browser_overlay_mode = False
            if self._browser_surface_should_be_visible:
                self.show()
            self._browser_surface_should_be_visible = False
        self._schedule_reposition()

    def set_projection_overlay_active(self, active: bool) -> None:
        """Keep the Linux browser toolbar below the expanded player overlay."""
        active = bool(active)
        if active == self._projection_overlay_active:
            return
        self._projection_overlay_active = active

        surface = self._browser_surface
        if not self._browser_overlay_mode or surface is None:
            return
        if active:
            hide_themed_tooltip()
            surface.hide()
            return

        # Navigation collapses the player before it updates browser mode.
        # Defer restoration so a page switch cannot flash the transient window.
        QTimer.singleShot(0, self._restore_browser_surface_after_projection)

    def _restore_browser_surface_after_projection(self) -> None:
        surface = self._browser_surface
        if (
            surface is None
            or not self._browser_overlay_mode
            or self._projection_overlay_active
            or not self._browser_surface_should_be_visible
        ):
            return
        self._ensure_transient_parent()
        surface.show()
        self._ensure_transient_parent()
        self._reposition()

    def _ensure_browser_surface(self) -> _LinuxBrowserToolbarSurface | None:
        if self._browser_surface is not None:
            return self._browser_surface
        if self._anchor_window is None:
            return None

        surface = _LinuxBrowserToolbarSurface(self._bridge, self._anchor_window)
        surface.installEventFilter(self)
        self._browser_surface = surface

        monitor_button = QWidget(surface)
        monitor_button.setFixedSize(30, 30)
        monitor_button.move(6, (_QAT_H - 30) // 2)
        monitor_button.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        monitor_button.setStyleSheet("background: transparent; border: none;")
        self._browser_monitor_btn = monitor_button

        self.destroyed.connect(lambda _destroyed=None: _dispose_browser_toolbar_surface(surface))
        return surface

    def _ensure_transient_parent(self) -> None:
        if self._browser_surface is None or self._anchor_window is None:
            return
        window_handle = self._browser_surface.windowHandle()
        anchor_handle = self._anchor_window.windowHandle()
        if window_handle is not None and anchor_handle is not None:
            window_handle.setTransientParent(anchor_handle)

    def _active_surface(self) -> QQuickWidget:
        if self._browser_overlay_mode and self._browser_surface is not None:
            return self._browser_surface
        return self

    def _can_open_panel_on_hover(self) -> bool:
        return self._bridge.pillVisible and ToolbarPanel.open_for(self.window()) is None

    def _active_monitor_button(self) -> QWidget:
        if self._browser_overlay_mode and self._browser_monitor_btn is not None:
            return self._browser_monitor_btn
        return self._monitor_btn

    def _schedule_reposition(self) -> None:
        if self._reposition_pending:
            return
        self._reposition_pending = True
        QTimer.singleShot(0, self, self._run_scheduled_reposition)

    def _run_scheduled_reposition(self) -> None:
        self._reposition_pending = False
        self._reposition()

    def _anchor_point(self, x: int, y: int) -> QPoint:
        point = QPoint(x, y)
        if self._browser_overlay_mode and self._anchor_parent is not None:
            return self._anchor_parent.mapToGlobal(point)
        return point

    # ── Internal ──────────────────────────────────────────────────────────

    def _update_separator(self):
        visible = (
            self._bridge._obs_visible
            or self._bridge._scenes_visible
            or self._bridge._zoom_visible
        )
        self._bridge.set_separator_visible(visible)

    def _calc_pill_width(self) -> int:
        """Calculate total pill width from visible buttons."""
        items: list[int] = [30]  # monitor btn is always visible
        if self._bridge._background_song_visible:
            items.append(30)
        if self._bridge._separator_visible:
            items.append(1)
        if self._bridge._obs_visible:
            items.append(30)
        if self._bridge._scenes_visible:
            items.append(30)
        if self._bridge._zoom_visible:
            items.append(30)
        if self._bridge._remote_control_visible:
            items.append(30)
        items.append(22)  # minimize chevron
        # 6 px left margin + 6 px right margin + 3 px spacing between items
        return sum(items) + (len(items) - 1) * 3 + 12 + 4

    def _reposition(self):
        """Reposition the toolbar within its parent.

        IMPORTANT: only the *position* (x, y) changes — the widget size is
        permanently fixed at ``_QAT_MAX_W × _QAT_H`` to avoid recreating the
        OpenGL surface, which would destroy the alpha buffer on Windows.

        A QRegion mask is applied so that mouse events on the transparent
        padding either side of the pill pass through to the widgets behind.
        ``setMask()`` is safe here: it only changes the input/paint clip
        region, NOT the surface dimensions, so the alpha buffer is preserved.
        """
        p = self._anchor_parent
        if not p:
            return
        surface = self._active_surface()
        monitor_button = self._active_monitor_button()

        base_y = p.height() - _QAT_BAR_H - _QAT_MARGIN_B - _QAT_H

        if _MAC:
            self._reposition_solid(p, base_y)
            return

        pill_w = self._calc_pill_width()
        if self._minimized:
            # Position so that only the miniTab (right-aligned in QML) is
            # visible at the parent's right edge.
            x = p.width() - _QAT_MAX_W
            surface.move(self._anchor_point(x, base_y))
            # Mask: only the miniTab area at the right edge is interactive.
            mini_x = _QAT_MAX_W - _QAT_MINI_W
            mini_y = (_QAT_H - _QAT_MINI_H) // 2
            if _LINUX:
                surface.setMask(
                    _rounded_region(_QAT_MINI_W, _QAT_MINI_H, _QAT_MINI_RADIUS)
                    .translated(mini_x, mini_y))
            else:
                surface.setMask(QRegion(mini_x, mini_y, _QAT_MINI_W, _QAT_MINI_H))
        else:
            # Centre the *visible pill* within the parent.
            # The pill is centred inside the fixed-width QML root, so we
            # centre the entire QQuickWidget based on _QAT_MAX_W.
            x = (p.width() - _QAT_MAX_W) // 2
            surface.move(self._anchor_point(x, base_y))
            # Mask: expose only the pill so the surrounding transparent pixels pass
            # clicks through. On Linux the mask is rounded to the pill radius so the
            # corners are clipped out (the QQuickWidget renders them black there);
            # Windows keeps the proven rectangle + QML alpha for the rounding.
            pill_x = (_QAT_MAX_W - pill_w) // 2
            if _LINUX:
                surface.setMask(
                    _rounded_region(pill_w, _QAT_H, _QAT_PILL_RADIUS).translated(pill_x, 0))
            else:
                surface.setMask(QRegion(pill_x, 0, pill_w, _QAT_H))
            # Keep the monitor-button popup anchor aligned with the pill.
            monitor_button.move(pill_x + 6, (_QAT_H - 30) // 2)
        if self._browser_overlay_mode:
            surface.raise_()

    def _reposition_solid(self, p, base_y: int) -> None:
        """macOS solid-mode placement.

        The widget is sized to its visible content so there is no transparent
        padding (which would render black). No mask is needed — the widget *is*
        the pill. Rounded corners are clipped on the native layer afterwards.
        """
        self.clearMask()
        if self._minimized:
            w, h = _QAT_MINI_W, _QAT_MINI_H
            x = p.width() - w
            y = base_y + (_QAT_H - _QAT_MINI_H) // 2
        else:
            w, h = self._calc_pill_width(), _QAT_H
            x = (p.width() - w) // 2
            y = base_y
            self._monitor_btn.move(6, (_QAT_H - 30) // 2)
        self.setFixedSize(w, h)
        self.move(x, y)
        self._apply_mac_corners()

    def _apply_animation_mask(self, surface) -> None:
        """Mask the surface to the rounded pill while it slides.

        The pill content stays full-width and centred inside the fixed-width
        surface during the slide, and the mask is in surface-local coordinates so
        it travels with the surface. Clearing the mask instead (as before) exposed
        the transparent padding, which a ``QQuickWidget`` paints **black** on Linux
        — the "black background when moving" artifact. Windows keeps its proven
        QML-alpha rounding, so an unmasked surface is fine there.
        """
        if _LINUX:
            pill_w = self._calc_pill_width()
            pill_x = (_QAT_MAX_W - pill_w) // 2
            surface.setMask(
                _rounded_region(pill_w, _QAT_H, _QAT_PILL_RADIUS).translated(pill_x, 0)
            )
        else:
            surface.clearMask()

    def _toggle_minimize(self):
        self._popup_hover.cancel()
        hide_themed_tooltip()
        p = self._anchor_parent
        if not p:
            return
        surface = self._active_surface()

        base_y = p.height() - _QAT_BAR_H - _QAT_MARGIN_B - _QAT_H

        if _MAC:
            self._toggle_minimize_solid(p, base_y)
            return

        if self._minimized:
            # ── Expand ────────────────────────────────────────────────────
            self._minimized = False
            self._bridge.set_mini_visible(False)
            self._bridge.set_pill_visible(True)

            target_x = (p.width() - _QAT_MAX_W) // 2

            # Start at the right edge so it slides in from the right.
            start_x = p.width() - _QAT_MAX_W
            start = self._anchor_point(start_x, base_y)
            target = self._anchor_point(target_x, base_y)
            surface.move(start)
            self._apply_animation_mask(surface)  # keep rounded pill; no black padding

            self._slide_anim.stop()
            self._slide_anim.setTargetObject(surface)
            self._slide_anim.setStartValue(start)
            self._slide_anim.setEndValue(target)
            self._slide_anim.start()
            QTimer.singleShot(_QAT_ANIM_MS + 20, self._reposition)
        else:
            # ── Minimize ──────────────────────────────────────────────────
            self._minimized = True
            target_x = p.width() - _QAT_MAX_W

            self._apply_animation_mask(surface)  # keep rounded pill; no black padding
            self._slide_anim.stop()
            self._slide_anim.setTargetObject(surface)
            self._slide_anim.setStartValue(surface.pos())
            self._slide_anim.setEndValue(self._anchor_point(target_x, base_y))
            self._slide_anim.finished.connect(self._on_min_done, Qt.ConnectionType.UniqueConnection)
            self._slide_anim.start()

    def _on_min_done(self):
        if self._minimized:
            self._bridge.set_pill_visible(False)
            self._bridge.set_mini_visible(True)
            self._reposition()

    def _toggle_minimize_solid(self, p, base_y: int) -> None:
        """macOS minimize/expand: animate the full geometry (content-sized)."""
        pill_w = self._calc_pill_width()
        pill_geo = QRect((p.width() - pill_w) // 2, base_y, pill_w, _QAT_H)
        mini_geo = QRect(
            p.width() - _QAT_MINI_W,
            base_y + (_QAT_H - _QAT_MINI_H) // 2,
            _QAT_MINI_W,
            _QAT_MINI_H,
        )

        # Unlock the fixed size so the geometry animation can change it.
        self.setMinimumSize(0, 0)
        self.setMaximumSize(_QAT_MAX_W, _QAT_H)
        self.clearMask()
        self._slide_anim.stop()

        if self._minimized:
            # ── Expand ────────────────────────────────────────────────────
            self._minimized = False
            self._bridge.set_mini_visible(False)
            self._bridge.set_pill_visible(True)
            self.setGeometry(mini_geo)
            self._slide_anim.setStartValue(mini_geo)
            self._slide_anim.setEndValue(pill_geo)
            self._slide_anim.start()
            QTimer.singleShot(_QAT_ANIM_MS + 20, self._reposition)
        else:
            # ── Minimize ──────────────────────────────────────────────────
            self._minimized = True
            self._slide_anim.setStartValue(self.geometry())
            self._slide_anim.setEndValue(mini_geo)
            self._slide_anim.finished.connect(self._on_min_done, Qt.ConnectionType.UniqueConnection)
            self._slide_anim.start()

    def _on_obs_clicked(self):
        hide_themed_tooltip()
        if not self._obs or not self._obs.is_connected:
            return
        scenes = self._obs.scenes
        current = self._obs.current_scene or ""
        idle_scene = self._obs_settings.default_scene()
        media_scene = self._obs_settings.media_window_scene()
        popup = self._ensure_scene_popup()
        if popup.isVisible():
            return
        popup.populate(scenes, current, idle_scene, media_scene)
        popup.show_above(self._active_surface())
        if not scenes:
            self._obs.request_scenes_refresh()

    def _on_solin_scenes_clicked(self) -> None:
        hide_themed_tooltip()
        popup = self._ensure_solin_scene_popup()
        if popup is None or popup.docked:
            return  # attached to the window: already on screen, nothing to toggle
        if popup.isVisible():
            popup.hide()
            return
        surface = self._active_surface()
        root = surface.rootObject()
        trigger = root.findChild(QQuickItem, "toolbarScenesButton") if root is not None else None
        popup.show_above(surface, trigger=trigger)

    def _on_background_song_clicked(self):
        hide_themed_tooltip()
        if not self._background_song_panel or not self._background_song:
            return
        if not self._background_song.is_enabled:
            return
        self._background_song_panel.show_above(self._active_surface())

    def _on_zoom_clicked(self):
        hide_themed_tooltip()
        if self._hosted_meeting_mode:
            self.hosted_meeting_requested.emit()
            return
        if not self._zoom or not self._zoom_enabled:
            return
        panel = self._ensure_zoom_panel()
        panel.set_split_meeting_actions(
            self._auto_key_settings.is_enabled()
            and any(
                action.enabled
                and action.event in (EVENT_ZOOM_BEFORE_MEETING, EVENT_ZOOM_AFTER_MEETING)
                for action in self._auto_key_settings.actions()
            )
        )
        panel.show_above(self._active_surface())

    def _on_remote_control_clicked(self) -> None:
        hide_themed_tooltip()
        if not self._remote_enabled:
            return
        self._ensure_remote_sessions_popup().show_above(self._active_surface())

    # ── i18n ──────────────────────────────────────────────────────────────

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self._bridge.update_translations()
            self._sync_background_song_state()
            self._sync_solin_scene_state()
            self._sync_remote_control_state()
        super().changeEvent(event)
