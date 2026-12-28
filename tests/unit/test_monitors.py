from PySide6.QtCore import QObject, QSize
from PySide6.QtTest import QSignalSpy

from solin.core.projection import ProjectionGeometry
from solin.features.monitors.displays import Display, DisplayTopology, identity
from solin.features.monitors.presenter import Monitors
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences


class Screens(DisplayTopology):
    def __init__(self, parent: QObject):
        QObject.__init__(self, parent)
        self.connected: tuple[Display, ...] = (
            Display("display1", "A", "Projector", 1920, 1200),
            Display("display2", "B", "Clock", 1024, 768),
        )

    def secondary(self) -> tuple[Display, ...]:
        return self.connected


def test_known_panel_follows_serial_across_ports_and_distinguishes_unnumbered_panels():
    bounds = (0, 0, 1024, 768)
    assert identity("A", "B", "SN", "1", bounds) == identity("A", "B", "SN", "2", bounds)
    assert identity("A", "B", "", "1", bounds) != identity("A", "B", "", "2", bounds)
    assert identity("", "", "", "HDMI", bounds) == "HDMI|0,0,1024,768"


def test_bulk_media_actions_skip_reservations_and_do_not_affect_windowed_output():
    parent = QObject()
    settings = Preferences(ProfileData(), parent)
    monitors = Monitors(settings, parent, Screens(parent))
    geometry = ProjectionGeometry(monitors.output_size)
    assert geometry.aspect_ratio() == 1.6
    assert geometry.frame_size() == QSize(1920, 1200)
    assert not monitors.assign("display2", "timer")
    assert monitors.assign("display2", "timer", replace="media")
    monitors.setWindowed(True)
    monitors.setAll(False)
    assert geometry.aspect_ratio() == 16 / 9
    assert geometry.frame_size() == QSize(1920, 1080)
    assert monitors.active_handles() == ["windowed"]
    monitors.setAll(True)
    assert monitors.active_handles() == ["display1", "windowed"]
    assert settings.monitor_owner("B") == "timer"
    monitors.setMedia("display1", False)
    monitors.setWindowed(False)
    assert not monitors.active_handles()


def test_takeover_checks_current_owner_and_connection_at_confirmation():
    parent = QObject()
    settings = Preferences(ProfileData(monitor_allocations=(("B", "timer"),)), parent)
    screens = Screens(parent)
    monitors = Monitors(settings, parent, screens)
    conflict = QSignalSpy(monitors.takeoverRequested)
    monitors.setMedia("display2", True)
    assert conflict.count() == 1
    assert settings.monitor_owner("B") == "timer"
    screens.connected = (Display("display3", "B", "Clock", 1024, 768),)
    screens.changed.emit()
    monitors.confirmTakeover("display2")
    assert not monitors.active_handles()
    assert monitors.assign("display3", "off", replace="timer")
    monitors.confirmTakeover("display3")
    assert settings.monitor_owner("B") == "off"
    assert monitors.assign("display3", "timer")
    monitors.confirmTakeover("display3")
    assert monitors.active_handles() == ["display3"]
    assert monitors.output_size() == QSize(1024, 768)


def test_output_progress_clears_on_failure_and_disconnect():
    parent = QObject()
    screens = Screens(parent)
    monitors = Monitors(Preferences(ProfileData(), parent), parent, screens)
    monitors.reportStatus("display1", "waiting")
    monitors.reportStatus("display2", "waiting")
    monitors.reportStatus("display1", "failed")
    assert monitors.property("waiting") == ["display2"]
    assert monitors.property("failures") == ["display1"]
    screens.connected = ()
    screens.changed.emit()
    monitors.reportStatus("display1", "waiting")
    assert not monitors.waiting and not monitors.failures


def test_only_a_visible_output_without_a_local_failure_can_wake_the_renderer():
    parent = QObject()
    monitors = Monitors(Preferences(ProfileData(), parent), parent, Screens(parent))
    assert not monitors.has_usable_output
    monitors.reportStatus("display1", "failed")
    assert not monitors.has_usable_output
    monitors.reportStatus("display2", "offline")
    assert monitors.property("failures") == ["display1", "display2"]
    assert monitors.has_usable_output
    monitors.reportStatus("display2", "hidden")
    assert not monitors.has_usable_output
    monitors.reportStatus("display2", "waiting")
    assert monitors.has_usable_output
    monitors.setMedia("display2", False)
    monitors.reportStatus("display2", "ready")
    assert not monitors.has_usable_output


def test_render_bound_preserves_the_output_aspect_and_orientation():
    for output in (QSize(7680, 4320), QSize(4320, 7680)):
        size = ProjectionGeometry(lambda output=output: output).frame_size()
        assert size.width() * output.height() == size.height() * output.width()
        assert size.width() * size.height() * 4 <= 64 * 1024**2
