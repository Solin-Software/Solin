import pytest

from PySide6.QtCore import QDateTime
from PySide6.QtGui import QImage

from solin.controllers import projection_window_controller as projection_controller
from solin.controllers.projection_window_controller import (
    ProjectionWindowContext,
    ProjectionWindowController,
)
from solin.core.projection.application import ProjectionSession
from solin.core.projection.idle_media import IdleMediaRequest
from solin.core.projection.image_framing import (
    IDENTITY_IMAGE_TRANSFORM,
    ImageTransform,
)
from solin.core.timer.models import MediaCountdownPresentation


class _ProjectionIntegrationsStub:
    def __init__(self):
        self.synced = 0
        self.obs_syncs = []

    def sync_projection_integrations(self):
        self.synced += 1

    def sync_obs_scene(self, active):
        self.obs_syncs.append(active)


class _SettingsWidgetStub:
    projected_yeartext = ("Quote", "Reference", "E")


class _CountTargetStub:
    def __init__(self):
        self.counts = []

    def set_screen_count(self, count):
        self.counts.append(count)


class _MonitorPopupStub:
    def __init__(self):
        self.idle_paths = []
        self.populate_args = None
        self.anchor = None
        self.hidden = False

    def _sync_idle_ui(self, path):
        self.idle_paths.append(path)

    def populate(self, screens_info, *, floating_active, idle_media_path):
        self.populate_args = (screens_info, floating_active, idle_media_path)

    def show_above(self, anchor):
        self.anchor = anchor
        self.hidden = False

    def isVisible(self):
        return self.anchor is not None and not self.hidden

    def hide_animated(self):
        self.hidden = True


class _ScreenStub:
    def __init__(self, name):
        self._name = name

    def name(self):
        return self._name


class _ProjectionWindowStub:
    def __init__(self, screen=None, index=None):
        self._screen = screen
        self.native_output_active = False
        self.index = index
        self.cleared = 0
        self.transforms = []
        self.faded = False
        self.video_started = False
        self.images = []
        self.image_initial_transforms = []
        self.timers = []
        self.blinks = []
        self.yearly = []
        self.refit_to = []

    def screen(self):
        return self._screen

    def set_yearly_text(self, quote, reference, api_code=""):
        self.yearly.append((quote, reference, api_code))

    def clear(self):
        self.cleared += 1

    def set_image_transform(self, zoom, norm_x, norm_y, *, animate=True):
        self.transforms.append((zoom, norm_x, norm_y, animate))

    def refit_to_screen(self, screen):
        self.refit_to.append(screen)

    def fade_out_and_close(self):
        self.faded = True

    def begin_video(self):
        self.video_started = True

    def show_image_from_url_data(self, data, *, initial_transform=None):
        self.images.append(data)
        self.image_initial_transforms.append(initial_transform)

    def set_timer_blink(self, on):
        self.blinks.append(on)

    def show_timer(self, remaining, total, presentation, *, session_id, blink_on):
        self.timers.append((remaining, total, presentation))
        if blink_on:
            self.blinks.append(True)


def _patch_projection_window(monkeypatch):
    """Replace the real ProjectionWindow with a stub factory and return a list
    that records every instance created (in construction order)."""
    created: list[_ProjectionWindowStub] = []

    def _factory(screen, index, _font_manager):
        win = _ProjectionWindowStub(screen, index)
        created.append(win)
        return win

    monkeypatch.setattr(
        "solin.controllers.projection_window_controller.ProjectionWindow",
        _factory,
    )
    return created


def _patch_secondary_screens(monkeypatch, screens):
    monkeypatch.setattr(
        "solin.controllers.projection_window_controller.ScreenManager.secondary_screens",
        staticmethod(lambda: screens),
    )


class _WindowStub:
    def __init__(self):
        self.projection_session = ProjectionSession()
        self.countdown_id = None
        self._projection_integrations = _ProjectionIntegrationsStub()
        self.settings_widget = _SettingsWidgetStub()
        self.proj_bar = _CountTargetStub()
        self._quick_toolbar = _CountTargetStub()
        self._monitor_popup = _MonitorPopupStub()
        self.font_manager = object()
        self.idle_requests = []

    def tr(self, text):
        return text


def _projection_context(window: _WindowStub) -> ProjectionWindowContext:
    return ProjectionWindowContext(
        session=window.projection_session,
        countdown_session_id=lambda: window.countdown_id,
        font_manager=window.font_manager,
        secondary_screens=lambda: projection_controller.ScreenManager.secondary_screens(),
        sync_projection_integrations=(window._projection_integrations.sync_projection_integrations),
        sync_obs_scene=window._projection_integrations.sync_obs_scene,
        yearly_text=lambda: window.settings_widget.projected_yeartext,
        request_idle_media=window.idle_requests.append,
        set_projection_screen_count=window.proj_bar.set_screen_count,
        set_toolbar_screen_count=window._quick_toolbar.set_screen_count,
        monitor_popup=lambda: window._monitor_popup,
        dialog_parent=window,
        timer_output=lambda: getattr(window, "timer_output", None),
        timer_bridge=lambda: getattr(window, "timer_bridge", None),
    )


def test_all_windows_includes_floating_preview_when_present():
    window = _WindowStub()
    secondary = _ProjectionWindowStub()
    floating = _ProjectionWindowStub()
    window.projection_session.projection_windows = [secondary]
    window.projection_session.floating_preview_window = floating

    controller = ProjectionWindowController(_projection_context(window))

    assert controller.all_windows() == [secondary, floating]


def test_qt_windows_follow_presentation_changes_without_changing_the_registry():
    window = _WindowStub()
    physical, floating = _ProjectionWindowStub(), _ProjectionWindowStub()
    window.projection_session.projection_windows = [physical]
    window.projection_session.floating_preview_window = floating
    controller = ProjectionWindowController(_projection_context(window))
    physical.native_output_active = True
    assert controller.has_native_output()
    assert controller.qt_windows() == [floating]
    physical.native_output_active = False
    floating.native_output_active = True
    assert controller.qt_windows() == [physical]
    assert controller.all_windows() == [physical, floating]
    assert controller.has_native_output()
    floating.native_output_active = False
    assert not controller.has_native_output()


def test_tree_idle_request_uses_shared_confirmation_before_applying(
    tmp_path,
    monkeypatch,
):
    image = tmp_path / "idle.png"
    thumbnail = tmp_path / "idle-thumb.jpg"
    image.write_bytes(b"image")
    thumbnail_image = QImage(16, 9, QImage.Format.Format_RGB32)
    thumbnail_image.fill(0xFF224466)
    assert thumbnail_image.save(str(thumbnail), "JPEG")
    window = _WindowStub()
    controller = ProjectionWindowController(_projection_context(window))
    confirmations = []
    applied = []

    def confirm(title, *, pixmap, parent):
        confirmations.append((title, pixmap, parent))
        return True

    monkeypatch.setattr(projection_controller, "confirm_set_as_idle", confirm)
    controller.on_idle_media_changed = applied.append

    controller.request_idle_media(
        IdleMediaRequest(
            title="Idle image",
            path=str(image),
            media_type="image",
            thumbnail_path=str(thumbnail),
        )
    )

    assert len(confirmations) == 1
    assert confirmations[0][0] == "Idle image"
    assert confirmations[0][1] is not None
    assert confirmations[0][1].size() == thumbnail_image.size()
    assert confirmations[0][2] is window
    assert applied == [str(image)]


def test_tree_idle_request_rejects_a_source_removed_before_confirmation(
    tmp_path,
    monkeypatch,
):
    confirmations = []
    window = _WindowStub()
    controller = ProjectionWindowController(_projection_context(window))
    monkeypatch.setattr(
        projection_controller,
        "confirm_set_as_idle",
        lambda *_args, **_kwargs: confirmations.append(True),
    )

    controller.request_idle_media(
        IdleMediaRequest(
            title="Missing",
            path=str(tmp_path / "missing.mp4"),
            media_type="video",
        )
    )

    assert confirmations == []


# ── image zoom/pan transform persistence ─────────────────────────────────────


def test_image_transform_replayed_to_new_surface_instantly():
    window = _WindowStub()
    window.projection_session.set_state(
        {
            "type": "image",
            "data": b"img",
            "transform": (1.5, 0.2, -0.1),
        }
    )
    controller = ProjectionWindowController(_projection_context(window))
    win = _ProjectionWindowStub()

    controller.apply_full_state_to_window(win)

    assert win.images == [b"img"]
    # Replayed without animation so the new surface matches the others at once.
    assert win.image_initial_transforms == [ImageTransform(1.5, 0.2, -0.1)]
    assert win.transforms == []


def test_identity_image_transform_is_not_replayed():
    window = _WindowStub()
    window.projection_session.set_state(
        {
            "type": "image",
            "data": b"img",
            "transform": (1.0, 0.0, 0.0),
        }
    )
    controller = ProjectionWindowController(_projection_context(window))
    win = _ProjectionWindowStub()

    controller.apply_full_state_to_window(win)

    assert win.images == [b"img"]
    assert win.image_initial_transforms == [IDENTITY_IMAGE_TRANSFORM]
    assert win.transforms == []


def test_restore_state_to_window_applies_visual_states():
    window = _WindowStub()
    controller = ProjectionWindowController(_projection_context(window))
    win = _ProjectionWindowStub()

    window.projection_session.set_state({"type": "video", "is_audio": False})
    controller.restore_state_to_window(win)
    window.projection_session.set_state({"type": "image", "data": b"image"})
    controller.restore_state_to_window(win)
    window.projection_session.set_state(
        {
            "type": "timer",
            "target_dt": QDateTime.currentDateTime().addSecs(60),
            "remaining": 42,
            "total": 120,
            "presentation": MediaCountdownPresentation.YEARLY_TEXT.value,
        }
    )
    controller.restore_state_to_window(win)

    assert win.video_started is True
    assert win.images == [b"image"]
    assert win.timers == [(42, 120, MediaCountdownPresentation.YEARLY_TEXT)]


def test_on_monitor_manager_requested_populates_active_screens(monkeypatch):
    window = _WindowStub()
    screens = [_ScreenStub("A"), _ScreenStub("B")]
    window.projection_session.projection_windows = [_ProjectionWindowStub(screens[1])]
    window.projection_session.floating_preview_window = _ProjectionWindowStub()
    window.projection_session.set_idle_media_path("idle.png")
    controller = ProjectionWindowController(_projection_context(window))
    monkeypatch.setattr(
        "solin.controllers.projection_window_controller.ScreenManager.secondary_screens",
        staticmethod(lambda: screens),
    )

    controller.on_monitor_manager_requested("button")

    screens_info, floating_active, idle_path = window._monitor_popup.populate_args
    assert [item["active"] for item in screens_info] == [False, True]
    assert floating_active is True
    assert idle_path == "idle.png"
    assert window._monitor_popup.anchor == "button"


def test_on_monitor_all_false_deactivates_every_screen(monkeypatch):
    window = _WindowStub()
    screens = [_ScreenStub("A"), _ScreenStub("B")]
    win = _ProjectionWindowStub(screens[0])
    window.projection_session.projection_windows = [win]
    controller = ProjectionWindowController(_projection_context(window))
    monkeypatch.setattr(
        "solin.controllers.projection_window_controller.ScreenManager.secondary_screens",
        staticmethod(lambda: screens),
    )

    controller.on_monitor_all(False)

    assert window.projection_session.media_hidden_screen_names == {"A", "B"}
    assert win.faded is True
    assert window.projection_session.projection_windows == []
    assert window.proj_bar.counts == [0]
    assert window._quick_toolbar.counts == [0]
    assert window._projection_integrations.synced == 1
    assert window._monitor_popup.hidden is True


# ── apply_full_state_to_window — the single source of truth ──────────────────


def test_apply_full_state_restores_application_state_without_idle_pixels():
    window = _WindowStub()
    window.projection_session.set_idle_media_path("bg.png")
    window.projection_session.set_state({"type": "image", "data": b"img"})
    controller = ProjectionWindowController(_projection_context(window))
    win = _ProjectionWindowStub()

    controller.apply_full_state_to_window(win)

    assert win.yearly == [("Quote", "Reference", "E")]
    assert win.images == [b"img"]


def test_apply_full_state_restores_yeartext_without_custom_idle():
    window = _WindowStub()
    window.projection_session.set_idle_media_path("")
    controller = ProjectionWindowController(_projection_context(window))
    win = _ProjectionWindowStub()

    controller.apply_full_state_to_window(win)


def test_restore_audio_projection_keeps_visual_surface_on_idle():
    window = _WindowStub()
    window.projection_session.set_state({"type": "video", "is_audio": True})
    controller = ProjectionWindowController(_projection_context(window))
    win = _ProjectionWindowStub()

    controller.restore_state_to_window(win)

    assert win.cleared == 1
    assert not win.video_started


def test_fallback_restores_zero_and_the_current_blink():
    window = _WindowStub()
    controller = ProjectionWindowController(_projection_context(window))
    window.projection_session.set_state({
        "type": "timer", "remaining": 0, "total": 60,
        "presentation": MediaCountdownPresentation.YEARLY_TEXT.value, "blink_on": True,
    })
    view = _ProjectionWindowStub()

    controller.restore_state_to_window(view)

    assert view.timers == [(0, 60, MediaCountdownPresentation.YEARLY_TEXT)]
    assert view.blinks == [True]


@pytest.mark.parametrize("remaining", [1, 0])
def test_reconcile_keeps_the_running_countdown_past_its_deadline(monkeypatch, remaining):
    window = _WindowStub()
    session = window.projection_session
    session.set_state({
        "type": "timer", "target_dt": QDateTime.currentDateTime().addSecs(-1),
        "remaining": remaining, "total": 60, "presentation": "circular",
    })
    _patch_secondary_screens(monkeypatch, [_ScreenStub("A")])
    created = _patch_projection_window(monkeypatch)
    window.countdown_id = session.session_id
    controller = ProjectionWindowController(_projection_context(window))

    controller.reconcile_projection_windows()

    assert session.state_type == "timer"
    assert created[0].timers == [(remaining, 60, MediaCountdownPresentation.CIRCULAR)]
    assert not window._projection_integrations.obs_syncs


def test_normalize_expired_state_collapses_dead_timer():
    window = _WindowStub()
    window.projection_session.set_state(
        {
            "type": "timer",
            "target_dt": QDateTime.currentDateTime().addSecs(-10),
            "total": 60,
        }
    )
    controller = ProjectionWindowController(_projection_context(window))

    controller._normalize_expired_state()

    assert window.projection_session.state == {"type": "idle"}
    assert window._projection_integrations.obs_syncs == [False]


def test_expired_timer_recovery_does_not_override_a_synchronous_replacement(monkeypatch):
    window = _WindowStub()
    session = window.projection_session
    session.set_state({"type": "timer", "target_dt": QDateTime.currentDateTime().addSecs(-1)})
    controller = ProjectionWindowController(_projection_context(window))
    _patch_secondary_screens(monkeypatch, [])

    def start_replacement():
        if session.state_type == "idle":
            session.set_state({"type": "image"})

    session.subscribe(start_replacement)
    controller.open_projection_windows()

    assert session.state_type == "image"
    assert not window._projection_integrations.obs_syncs


def test_normalize_expired_state_keeps_live_timer_in_its_final_second(monkeypatch):
    window = _WindowStub()
    now = QDateTime.fromString("2026-06-08T19:30:00", "yyyy-MM-ddTHH:mm:ss")
    monkeypatch.setattr(projection_controller.QDateTime, "currentDateTime", lambda: now)
    state = {
        "type": "timer",
        "target_dt": now.addMSecs(500),
        "remaining": 1,
        "total": 120,
    }
    window.projection_session.set_state(state)
    controller = ProjectionWindowController(_projection_context(window))

    controller._normalize_expired_state()

    assert window.projection_session.state == state
    assert window._projection_integrations.obs_syncs == []


# ── reconcile on hot-plug — the idle-media regression ────────────────────────


def test_reconcile_new_monitor_leaves_idle_composition_to_engine(monkeypatch):
    """Connecting a monitor restores routing without injecting idle pixels."""
    window = _WindowStub()
    window.projection_session.set_idle_media_path("idle.png")
    screen_a, screen_b = _ScreenStub("A"), _ScreenStub("B")
    existing = _ProjectionWindowStub(screen_a)
    window.projection_session.projection_windows = [existing]
    controller = ProjectionWindowController(_projection_context(window))

    created = _patch_projection_window(monkeypatch)
    _patch_secondary_screens(monkeypatch, [screen_a, screen_b])

    controller.reconcile_projection_windows()

    # Existing window kept and refit — never recreated, idle untouched.
    assert existing in window.projection_session.projection_windows
    assert existing.refit_to == [screen_a]
    # Exactly one new window for B; libobs owns its idle composition.
    assert len(created) == 1
    new_win = created[0]
    assert new_win.screen() is screen_b
    assert new_win in window.projection_session.projection_windows


def test_reconcile_restores_windows_after_screen_identity_swap(monkeypatch):
    """Screen identity swaps restore targets without preparing idle again."""
    window = _WindowStub()
    window.projection_session.set_idle_media_path("idle.png")
    stale = _ScreenStub("OLD")
    screen_b, screen_c = _ScreenStub("B"), _ScreenStub("C")
    orphan = _ProjectionWindowStub(stale)
    window.projection_session.projection_windows = [orphan]
    controller = ProjectionWindowController(_projection_context(window))

    created = _patch_projection_window(monkeypatch)
    _patch_secondary_screens(monkeypatch, [screen_b, screen_c])

    controller.reconcile_projection_windows()

    assert orphan.faded is True
    assert orphan not in window.projection_session.projection_windows
    assert len(created) == 2
    assert {w.screen() for w in created} == {screen_b, screen_c}


def test_reconcile_skips_deactivated_screens(monkeypatch):
    window = _WindowStub()
    window.projection_session.set_idle_media_path("idle.png")
    window.projection_session.hide_media_on_screen_name("B")
    screen_a, screen_b = _ScreenStub("A"), _ScreenStub("B")
    existing = _ProjectionWindowStub(screen_a)
    window.projection_session.projection_windows = [existing]
    controller = ProjectionWindowController(_projection_context(window))

    created = _patch_projection_window(monkeypatch)
    _patch_secondary_screens(monkeypatch, [screen_a, screen_b])

    controller.reconcile_projection_windows()

    assert created == []
    assert window.projection_session.projection_windows == [existing]


def test_on_monitor_toggle_activate_preserves_engine_idle_ownership(monkeypatch):
    window = _WindowStub()
    window.projection_session.set_idle_media_path("idle.png")
    screen_a = _ScreenStub("A")
    controller = ProjectionWindowController(_projection_context(window))

    created = _patch_projection_window(monkeypatch)
    _patch_secondary_screens(monkeypatch, [screen_a])

    controller.on_monitor_manager_requested("button")
    controller.on_monitor_toggle(0, make_active=True)

    assert len(created) == 1
    assert created[0].yearly == [("Quote", "Reference", "E")]
    assert window._monitor_popup.isVisible()
    assert window._monitor_popup.populate_args[0][0]["active"]


def test_open_projection_windows_preserves_engine_idle_ownership(monkeypatch):
    window = _WindowStub()
    window.projection_session.set_idle_media_path("idle.png")
    screen_a, screen_b = _ScreenStub("A"), _ScreenStub("B")
    controller = ProjectionWindowController(_projection_context(window))

    created = _patch_projection_window(monkeypatch)
    _patch_secondary_screens(monkeypatch, [screen_a, screen_b])

    controller.open_projection_windows()

    assert len(created) == 2
    for w in created:
        assert w.yearly == [("Quote", "Reference", "E")]


def test_open_projection_window_restores_active_timer_when_creation_crosses_deadline(monkeypatch):
    window = _WindowStub()
    controller = ProjectionWindowController(_projection_context(window))
    target = QDateTime.fromString("2026-06-08T19:30:00", "yyyy-MM-ddTHH:mm:ss")
    now = target.addMSecs(-1)
    monkeypatch.setattr(projection_controller.QDateTime, "currentDateTime", lambda: now)
    window.projection_session.set_state({
        "type": "timer",
        "target_dt": target,
        "remaining": 1,
        "total": 60,
        "presentation": MediaCountdownPresentation.CIRCULAR.value,
    })
    _patch_secondary_screens(monkeypatch, [_ScreenStub("A")])

    def create_window(screen, index, _font_manager):
        nonlocal now
        now = target.addMSecs(1)
        return _ProjectionWindowStub(screen, index)

    monkeypatch.setattr(projection_controller, "ProjectionWindow", create_window)

    controller.open_projection_windows()

    (view,) = window.projection_session.projection_windows
    assert view.timers == [(1, 60, MediaCountdownPresentation.CIRCULAR)]


def test_idle_request_is_pending_until_engine_acknowledges_it(tmp_path):
    path = str(tmp_path / "idle.mp4")
    window = _WindowStub()
    session = window.projection_session
    session.set_idle_media_path("previous.png")
    session.set_state({"type": "image", "data": b"active image"})
    identity = (session.session_id, session.presentation_session_id)
    controller = ProjectionWindowController(_projection_context(window))

    controller.on_idle_media_changed(path)
    assert window.idle_requests == [path]
    assert session.idle_media_path == "previous.png"
    assert window._monitor_popup.idle_paths == ["previous.png"]

    session.set_idle_media_path(path)  # Runtime commits before emitting its UI signal.
    controller.on_idle_media_applied(path)
    assert session.idle_media_path == path
    assert window._monitor_popup.idle_paths == ["previous.png", path]
    assert (session.session_id, session.presentation_session_id) == identity
    assert session.state == {"type": "image", "data": b"active image"}
    assert window._projection_integrations.synced == 0
    assert window._projection_integrations.obs_syncs == []

    # A queued notification must not overwrite a more recent confirmed choice.
    controller.on_idle_media_applied("superseded.mp4")
    assert session.idle_media_path == path
    assert window._monitor_popup.idle_paths[-1] == path


def test_missing_idle_choice_is_delegated_without_clearing_confirmed_media():
    window = _WindowStub()
    window.projection_session.set_idle_media_path("previous.png")
    controller = ProjectionWindowController(_projection_context(window))

    controller.on_idle_media_changed("missing.mp4")

    assert window.idle_requests == ["missing.mp4"]
    assert window.projection_session.idle_media_path == "previous.png"
    assert window._monitor_popup.idle_paths == ["previous.png"]


@pytest.mark.parametrize("popup_present", [False, True])
def test_idle_clear_is_confirmed_asynchronously(popup_present):
    window = _WindowStub()
    if not popup_present:
        window._monitor_popup = None
    session = window.projection_session
    session.set_idle_media_path("previous.mp4")
    controller = ProjectionWindowController(_projection_context(window))

    controller.on_idle_media_changed("")
    assert window.idle_requests == [""]
    assert session.idle_media_path == "previous.mp4"
    if popup_present:
        assert window._monitor_popup.idle_paths == ["previous.mp4"]
    session.set_idle_media_path("")  # Runtime commits only after engine acceptance.
    controller.on_idle_media_applied("")
    assert session.idle_media_path == ""
    if popup_present:
        assert window._monitor_popup.idle_paths == ["previous.mp4", ""]


def test_projection_fallback_restores_active_image_with_configured_idle_media():
    window = _WindowStub()
    window.projection_session.set_idle_media_path("idle.mp4")
    window.projection_session.set_state({"type": "image", "data": b"active"})
    controller = ProjectionWindowController(_projection_context(window))
    target = _ProjectionWindowStub()

    controller.apply_full_state_to_window(target)

    assert target.yearly == [("Quote", "Reference", "E")]
    assert target.images == [b"active"]
