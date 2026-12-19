from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QMetaObject, QObject, QUrl, Signal
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from solin.core.foundation.settings_store import SettingsStore
from solin.core.integrations.automation import shortcuts
from solin.core.integrations.automation.auto_key_actions import (
    EVENT_MEDIA_ENDED,
    EVENT_MEDIA_PAUSED,
    EVENT_MEDIA_STARTED,
    EVENT_VIDEO_ENDED,
    EVENT_VIDEO_STARTED,
    KIND_SHORTCUT,
    KIND_USB_RELAY,
    AutoKeyAction,
)
from solin.core.integrations.automation.settings import (
    AutoKeySettingsStore,
    AutoShareSettingsStore,
    OBSSettingsStore,
    ZoomSettingsStore,
)
from solin.core.integrations.automation.usb_relay import (
    RelayError,
    RelayErrorKind,
    RelayPortInfo,
)
from solin.ui.qml.host import configure_qml_controls_style, current_qml_theme
from solin.ui.qml.settings.integrations import IntegrationSettings
from tests._qt import wait_until


class _Relay(QObject):
    finished = Signal(int, object)

    def __init__(self):
        super().__init__()
        self.commands: list[tuple[str, bool]] = []
        self.shutdowns: list[int] = []

    def set_state(self, port: str, on: bool) -> int:
        self.commands.append((port, on))
        return len(self.commands)

    def shutdown(self, timeout_ms: int = 0) -> bool:
        self.shutdowns.append(timeout_ms)
        return True


def _light_actions() -> list[AutoKeyAction]:
    return [
        AutoKeyAction("off", EVENT_MEDIA_STARTED, kind=KIND_USB_RELAY, relay_on=True),
        AutoKeyAction("on", EVENT_MEDIA_ENDED, kind=KIND_USB_RELAY, relay_on=False,
                      relay_port="COM3"),
        AutoKeyAction("disabled", EVENT_MEDIA_PAUSED, kind=KIND_USB_RELAY, relay_on=False,
                      enabled=False),
        AutoKeyAction("keys", EVENT_MEDIA_STARTED, "Ctrl+1"),
    ]


@pytest.fixture
def dispatcher(monkeypatch):
    monkeypatch.setattr(shortcuts, "RELAY_IDLE_DELAY_MS", 40)
    relay = _Relay()
    settings = SimpleNamespace(enabled=True, actions=_light_actions)
    dispatcher = shortcuts.AutoKeyDispatcher(
        SimpleNamespace(is_enabled=lambda: settings.enabled, actions=lambda: settings.actions()),
        relay=relay,
    )
    sent: list[str] = []
    monkeypatch.setattr(dispatcher, "_send", sent.append)
    yield SimpleNamespace(dispatcher=dispatcher, relay=relay, sent=sent, settings=settings)
    dispatcher.deleteLater()
    relay.deleteLater()


def test_media_start_switches_the_relay_at_once_and_still_sends_shortcuts(dispatcher):
    dispatcher.dispatcher.dispatch(EVENT_MEDIA_STARTED)
    assert dispatcher.relay.commands == [("", True)]
    wait_until(lambda: dispatcher.sent == ["Ctrl+1"], description="the shortcut is sent")


def test_media_end_waits_so_moving_between_items_never_flashes_the_light(dispatcher):
    d = dispatcher.dispatcher
    d.dispatch(EVENT_MEDIA_STARTED)
    d.dispatch(EVENT_MEDIA_ENDED)
    d.dispatch(EVENT_MEDIA_STARTED)  # the next item starts within the delay
    QTest.qWait(120)
    assert dispatcher.relay.commands == [("", True), ("", True)]

    d.dispatch(EVENT_MEDIA_ENDED)
    wait_until(lambda: dispatcher.relay.commands[-1] == ("COM3", False),
               description="the idle state is applied after the delay")
    assert len(dispatcher.relay.commands) == 3


def test_disabled_actions_and_a_disabled_feature_do_nothing(dispatcher):
    dispatcher.dispatcher.dispatch(EVENT_MEDIA_PAUSED)
    dispatcher.settings.enabled = False
    dispatcher.dispatcher.dispatch(EVENT_MEDIA_STARTED)
    dispatcher.dispatcher.restore_idle_state()
    assert dispatcher.relay.commands == []


def test_startup_and_shutdown_restore_the_idle_state_once(dispatcher):
    d = dispatcher.dispatcher
    d.restore_idle_state()
    assert dispatcher.relay.commands == [("COM3", False)]

    d.dispatch(EVENT_MEDIA_STARTED)
    d.dispatch(EVENT_MEDIA_ENDED)  # still waiting when Solin closes
    d.shutdown()
    d.shutdown()
    assert dispatcher.relay.commands == [("COM3", False), ("", True), ("COM3", False)]
    assert len(dispatcher.relay.shutdowns) == 1

    d.dispatch(EVENT_MEDIA_STARTED)
    d.restore_idle_state()
    QTest.qWait(100)
    assert len(dispatcher.relay.commands) == 3


def _video_light_actions() -> list[AutoKeyAction]:
    return [
        AutoKeyAction("off", EVENT_VIDEO_STARTED, kind=KIND_USB_RELAY, relay_on=True),
        AutoKeyAction("on", EVENT_VIDEO_ENDED, kind=KIND_USB_RELAY, relay_on=False),
    ]


def test_video_only_light_ignores_pictures_and_survives_back_to_back_videos(dispatcher):
    dispatcher.settings.actions = _video_light_actions
    d, commands = dispatcher.dispatcher, dispatcher.relay.commands
    d.dispatch(EVENT_MEDIA_STARTED)   # a picture: the light stays on
    assert commands == []
    d.dispatch(EVENT_VIDEO_STARTED)
    d.dispatch(EVENT_VIDEO_ENDED)     # between two videos
    d.dispatch(EVENT_VIDEO_STARTED)
    QTest.qWait(120)
    assert commands == [("", True), ("", True)]


def test_leaving_a_video_for_a_picture_turns_the_light_back_on_at_once(dispatcher):
    dispatcher.settings.actions = _video_light_actions
    d, commands = dispatcher.dispatcher, dispatcher.relay.commands
    d.dispatch(EVENT_VIDEO_STARTED)
    d.dispatch(EVENT_VIDEO_ENDED)
    d.dispatch(EVENT_MEDIA_ENDED)
    d.dispatch(EVENT_MEDIA_STARTED)   # a picture follows within the delay
    assert commands == [("", True), ("", False)]
    QTest.qWait(120)
    assert commands == [("", True), ("", False)]


def test_media_and_video_end_together_both_apply_and_both_restore_idle(dispatcher):
    dispatcher.settings.actions = lambda: _light_actions() + [
        AutoKeyAction("video-on", EVENT_VIDEO_ENDED, kind=KIND_USB_RELAY, relay_port="COM4"),
    ]
    d, commands = dispatcher.dispatcher, dispatcher.relay.commands
    d.dispatch(EVENT_VIDEO_ENDED)
    d.dispatch(EVENT_MEDIA_ENDED)
    wait_until(lambda: len(commands) == 2, description="both idle changes apply")
    assert commands == [("COM4", False), ("COM3", False)]
    d.restore_idle_state()
    assert commands[2:] == [("COM3", False), ("COM4", False)]


@pytest.fixture
def relay_domain():
    settings = SettingsStore.for_namespace(f"settings-relay-{uuid.uuid4().hex}", "test")
    keys = AutoKeySettingsStore(settings)
    relay = _Relay()
    ports = [RelayPortInfo("COM3", "USB-SERIAL CH340", True),
             RelayPortInfo("COM8", "Arduino", False)]
    domain = IntegrationSettings(
        obs_service=None, ndi_service=None, obs_settings=OBSSettingsStore(settings),
        zoom_settings=ZoomSettingsStore(settings),
        auto_share_settings=AutoShareSettingsStore(settings),
        auto_key_settings=keys, auto_share_accessibility_trusted=lambda: True,
        target_picker_factory=lambda **_kwargs: None,
        relay_controller=relay, relay_port_lister=lambda: list(ports),
    )
    yield SimpleNamespace(domain=domain, keys=keys, relay=relay, ports=ports)
    domain.cleanup()
    relay.deleteLater()
    settings.clear()


def test_editor_saves_a_relay_action_without_a_shortcut(relay_domain):
    domain = relay_domain.domain
    domain.invoke("addShortcut")
    assert [item["value"] for item in domain.state["relayPorts"]] == ["", "COM3", "COM8"]
    assert "LCUS-1" in domain.state["relayPorts"][1]["label"]

    domain.setValue("shortcutKind", KIND_USB_RELAY)
    domain.setValue("shortcutRelayOn", False)
    domain.setValue("shortcutRelayPort", "COM8")
    domain.setValue("shortcutRelayPort", "COM99")  # not offered: ignored
    domain.setValue("shortcutEvent", EVENT_MEDIA_ENDED)
    domain.invoke("saveShortcut")

    assert domain.state["shortcutEditorOpen"] is False
    [action] = relay_domain.keys.actions()
    assert (action.kind, action.event, action.relay_on, action.relay_port, action.sequence) == (
        KIND_USB_RELAY, EVENT_MEDIA_ENDED, False, "COM8", "")
    row = domain.state["shortcuts"][0]
    assert row["actionLabel"] == "USB relay off (COM8)"


def test_switching_back_to_a_shortcut_still_requires_a_key(relay_domain):
    domain = relay_domain.domain
    domain.invoke("addShortcut")
    domain.setValue("shortcutKind", KIND_USB_RELAY)
    domain.setValue("shortcutKind", KIND_SHORTCUT)
    domain.invoke("saveShortcut")
    assert domain.state["shortcutEditorOpen"] is True
    assert domain.state["shortcutError"]
    assert relay_domain.keys.actions() == []


def test_editing_keeps_a_saved_port_that_is_unplugged(relay_domain):
    relay_domain.keys.save_actions([
        AutoKeyAction("a", EVENT_MEDIA_STARTED, kind=KIND_USB_RELAY, relay_on=True,
                      relay_port="COM5"),
    ])
    domain = relay_domain.domain
    domain.invoke("editShortcut:a")
    assert domain.state["shortcutKind"] == KIND_USB_RELAY
    assert domain.state["shortcutRelayPort"] == "COM5"
    assert domain.state["relayPorts"][-1] == {"value": "COM5", "label": "COM5 (not connected)"}
    domain.invoke("saveShortcut")
    assert relay_domain.keys.actions()[0].relay_port == "COM5"


def test_test_button_sends_the_chosen_state_and_explains_the_result(relay_domain):
    domain, relay = relay_domain.domain, relay_domain.relay
    domain.invoke("addShortcut")
    domain.invoke("testRelay")  # a keyboard shortcut has nothing to test
    assert relay.commands == []

    domain.setValue("shortcutKind", KIND_USB_RELAY)
    domain.invoke("testRelay")
    assert relay.commands == [("", True)]
    assert domain.state["relayTestKind"] == "busy"
    relay.finished.emit(99, None)  # another request's result
    assert domain.state["relayTestKind"] == "busy"
    relay.finished.emit(1, None)
    assert domain.state["relayTestKind"] == "ok"

    domain.invoke("testRelay")
    relay.finished.emit(2, RelayError(RelayErrorKind.NOT_FOUND))
    assert domain.state["relayTestKind"] == "error"
    assert "LCUS-1" in domain.state["relayTestStatus"]

    domain.invoke("testRelay")
    relay.finished.emit(3, RelayError(RelayErrorKind.OPEN_FAILED, "COM3", "Access denied"))
    assert domain.state["relayTestStatus"] == "Could not open COM3: Access denied"


def test_qml_dialog_shows_relay_fields_only_for_relay_actions(relay_domain):
    configure_qml_controls_style()
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("settingsIntegrations", relay_domain.domain)
    engine.rootContext().setContextProperty("appTheme", current_qml_theme())
    errors: list[str] = []
    engine.warnings.connect(lambda warnings: errors.extend(item.toString() for item in warnings))
    engine.loadData(
        b'import QtQuick; import QtQuick.Controls; '
        b'ApplicationWindow { width: 420; height: 640; visible: true; SettingsShortcutDialog {} }',
        QUrl.fromLocalFile(str(Path("src/solin/qml/Solin/RelayTest.qml").resolve())),
    )
    QApplication.processEvents()
    assert engine.rootObjects(), errors
    window = engine.rootObjects()[0]
    try:
        dialog = window.findChild(QObject, "settingsShortcutDialog")
        kind = window.findChild(QObject, "settingsActionKind")
        port = window.findChild(QObject, "settingsRelayPort")
        capture = window.findChild(QObject, "settingsShortcutCapture")
        save = window.findChild(QObject, "settingsShortcutSave")
        relay_domain.domain.invoke("addShortcut")
        wait_until(lambda: dialog.property("opened"), description="the dialog opens")
        assert kind.property("visible") is True
        assert port.property("visible") is False
        assert capture.property("visible") is True
        assert save.property("enabled") is False

        relay_domain.domain.setValue("shortcutKind", KIND_USB_RELAY)
        QTest.qWait(20)
        assert dialog.property("relayMode") is True
        assert port.property("visible") is True
        assert port.property("count") == 3
        assert capture.property("visible") is False
        assert save.property("enabled") is True

        QMetaObject.invokeMethod(window.findChild(QObject, "settingsRelayTest"), "clicked")
        assert relay_domain.relay.commands == [("", True)]
        QMetaObject.invokeMethod(save, "clicked")
        wait_until(lambda: not dialog.property("visible"), description="saving closes the dialog")
        assert relay_domain.keys.actions()[0].kind == KIND_USB_RELAY

        relay_domain.domain.invoke("editShareHotkey")
        wait_until(lambda: dialog.property("opened"), description="the share dialog opens")
        assert kind.property("visible") is False
    finally:
        window.close()
        engine.deleteLater()
        QApplication.processEvents()
    assert errors == []
