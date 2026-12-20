"""Reactive settings for external integrations and projection automations."""

from __future__ import annotations

import sys
import uuid
from typing import Any, Callable

from PySide6.QtCore import QCoreApplication, QObject, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QKeySequence

from solin.core.foundation.constants import MEMORIZE_PRE_MEDIA_SCENE
from solin.core.integrations.automation.auto_key_actions import (
    AUTO_ACTION_KINDS,
    AUTO_KEY_EVENTS,
    KIND_SHORTCUT,
    KIND_USB_RELAY,
    AutoKeyAction,
    available_auto_key_events,
)
from solin.core.integrations.automation.control_shortcuts import (
    ControlShortcut,
    is_gamepad_trigger,
    parse_control_action,
)
from solin.core.integrations.automation.obs import OBSConnectionState
from solin.core.integrations.automation.settings import (
    AutoKeySettingsStore,
    AutoShareSettingsStore,
    ControlShortcutSettingsStore,
    OBSSettingsStore,
    ZoomSettingsStore,
)
from solin.core.integrations.automation.shortcuts import (
    canonical_control_trigger,
    canonical_keyboard_shortcut,
    windows_hotkey_for_sequence,
)
from solin.core.integrations.automation.usb_relay import (
    RelayError,
    RelayErrorKind,
    RelayPortInfo,
    UsbRelayController,
    list_relay_ports,
)
from solin.ui.auto_key_labels import auto_key_event_label
from solin.ui.control_shortcut_labels import (
    control_action_label,
    control_action_options,
    control_trigger_label,
)
from solin.ui.obs_status_text import translated_obs_status_text
from solin.ui.keyboard_shortcuts import built_in_shortcuts

from .domain import SettingsDomain


def _options(values: list[str]) -> list[dict[str, str]]:
    return [{"value": value, "label": value} for value in dict.fromkeys(values) if value]


def relay_error_text(error: object) -> str:
    """Explain a relay failure in the operator's language."""
    if not isinstance(error, RelayError):
        return QCoreApplication.translate("SettingsWidget", "The relay did not respond.")
    texts = {
        RelayErrorKind.NOT_FOUND: QCoreApplication.translate(
            "SettingsWidget", "No LCUS-1 relay was found. Connect it, or choose its port."),
        RelayErrorKind.SEVERAL_FOUND: QCoreApplication.translate(
            "SettingsWidget", "More than one LCUS-1 relay is connected. Choose the port to use."),
        RelayErrorKind.PORT_MISSING: QCoreApplication.translate(
            "SettingsWidget", "{port} is not connected."),
        RelayErrorKind.PERMISSION: QCoreApplication.translate(
            "SettingsWidget", "Solin is not allowed to open {port}."),
        RelayErrorKind.OPEN_FAILED: QCoreApplication.translate(
            "SettingsWidget", "Could not open {port}: {detail}"),
        RelayErrorKind.WRITE_FAILED: QCoreApplication.translate(
            "SettingsWidget", "Could not send the command to {port}: {detail}"),
    }
    text = texts[error.kind].format(port=error.port, detail=error.detail)
    if error.kind is RelayErrorKind.PERMISSION and sys.platform.startswith("linux"):
        text += " " + QCoreApplication.translate(
            "SettingsWidget", "Add your user to the dialout group, then sign in again.")
    return text


class IntegrationSettings(SettingsDomain):
    """Services are wired eagerly; no QML page must exist to receive their state."""

    zoom_enabled_toggled = Signal(bool)
    obs_stream_config_changed = Signal()
    shortcut_recording_changed = Signal(bool)
    control_editor_open_changed = Signal(bool)

    def __init__(
        self,
        *,
        obs_service: Any,
        ndi_service: Any,
        obs_settings: OBSSettingsStore,
        zoom_settings: ZoomSettingsStore,
        auto_share_settings: AutoShareSettingsStore,
        auto_key_settings: AutoKeySettingsStore,
        auto_share_accessibility_trusted: Callable[[], bool],
        target_picker_factory: Callable[..., Any],
        control_shortcut_settings: ControlShortcutSettingsStore | None = None,
        relay_controller: UsbRelayController | None = None,
        relay_port_lister: Callable[[], list[RelayPortInfo]] = list_relay_ports,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._obs = obs_service
        self._ndi = ndi_service
        self._obs_settings = obs_settings
        self._zoom_settings = zoom_settings
        self._auto_share_settings = auto_share_settings
        self._auto_key_settings = auto_key_settings
        self._accessibility_trusted = auto_share_accessibility_trusted
        self._target_picker_factory = target_picker_factory
        self._control_settings = control_shortcut_settings
        self._relay = relay_controller
        self._relay_port_lister = relay_port_lister
        self._relay_test_id = 0
        self._control_collection_id = ""
        self._control_scenes: dict[str, str] = {}
        self._control_status: dict[str, str] = {}
        self._refresh_control_registrations: Callable[[], dict[str, str]] | None = None
        self._shortcut_recording = False
        self._closed = False
        self._overlay = None
        self._connections: list[tuple[Any, Callable]] = []
        self._obs_message = ""
        self._obs_state = OBSConnectionState.DISCONNECTED
        self._scenes: list[str] = []
        self._ndi_sources: list[str] = []
        self._ndi_result_received = False
        self._ndi_error_message = ""
        self._password_edited = False
        self._obs_save_timer = QTimer(self)
        self._obs_save_timer.setSingleShot(True)
        self._obs_save_timer.setInterval(800)
        self._obs_save_timer.timeout.connect(self._save_obs_connection)
        self._permission_timer = QTimer(self)
        self._permission_timer.setSingleShot(True)
        self._permission_timer.setInterval(1000)
        self._permission_timer.timeout.connect(self.refresh_runtime)

        self.publish(
            obsEnabled=obs_settings.is_enabled(),
            obsPort=obs_settings.raw_websocket_port(), obsPassword="",
            obsConnectionError="", obsConnectionFeedback="",
            obsDefaultScene=obs_settings.default_scene(),
            obsMediaScene=obs_settings.media_window_scene(),
            ndiEnabled=obs_settings.ndi_enabled(), ndiSource=obs_settings.ndi_source(),
            ndiBusy=False, ndiStatus="", ndiStatusKind="",
            zoomAvailable=sys.platform == "win32", zoomEnabled=zoom_settings.is_enabled(),
            autoShareEnabled=auto_share_settings.is_enabled(),
            shareHotkey=auto_share_settings.ensure_hotkey(), shareTargetBusy=False,
            autoKeysEnabled=auto_key_settings.is_enabled(),
            controlKeysAvailable=control_shortcut_settings is not None,
            controlKeysBackground=bool(control_shortcut_settings
                                       and control_shortcut_settings.background_enabled()),
            controlKeysBackgroundAvailable=False,
            controlGamepadAvailable=False,
            shortcutControlMode=False, shortcutSequenceLabel="", shortcutCaptureSerial=0,
            shortcutEditorOpen=False, shortcutShareMode=False, shortcutId="",
            shortcutEvent=AUTO_KEY_EVENTS[0], shortcutSequence="", shortcutEnabled=True,
            shortcutError="", shortcutKind=KIND_SHORTCUT, shortcutRelayOn=True,
            shortcutRelayPort="", relayPorts=[], relayTestStatus="", relayTestKind="",
        )
        if self._obs is not None:
            self._connect(self._obs.state_changed, self._on_obs_state)
            self._connect(self._obs.scenes_updated, self._on_obs_scenes)
            self._obs_state = self._obs.state
            self._scenes = list(self._obs.scenes)
        if self._ndi is not None:
            self._connect(self._ndi.sources_ready, self._on_ndi_sources)
            self._connect(self._ndi.error, self._on_ndi_error)
        if self._relay is not None:
            self._connect(self._relay.finished, self._on_relay_finished)
        self.refresh_language()

    def _connect(self, signal: Any, callback: Callable) -> None:
        signal.connect(callback)
        self._connections.append((signal, callback))

    @Slot(str, "QVariant")
    def setValue(self, key: str, value: Any) -> None:  # noqa: N802
        if self._closed:
            return
        try:
            self._set_value(key, value)
        except (ValueError, OSError, RuntimeError) as error:
            self.fail(str(error))

    def _set_value(self, key: str, value: Any) -> None:
        if key in {"obsPort", "obsPassword"}:
            self.publish(**{key: str(value)}, obsConnectionError="", obsConnectionFeedback="")
            if key == "obsPassword":
                self._password_edited = True
            self._obs_save_timer.start()
            return
        if key in {"shortcutKind", "shortcutRelayOn", "shortcutRelayPort"}:
            if not self._state["shortcutEditorOpen"] or self._state["shortcutControlMode"]:
                return
            if key == "shortcutKind" and value not in AUTO_ACTION_KINDS:
                return
            if key == "shortcutRelayPort" and value not in {
                item["value"] for item in self._state["relayPorts"]
            }:
                return
            update = {key: bool(value) if key == "shortcutRelayOn" else str(value)}
            self.publish(**update, shortcutError="", relayTestStatus="", relayTestKind="")
            return
        if key in {"shortcutEvent", "shortcutSequence", "shortcutEnabled"}:
            if not self._state["shortcutEditorOpen"]:
                return
            if key == "shortcutEvent" and not self._editor_choice_allowed(value):
                return
            if key == "shortcutSequence":
                value = self._editor_sequence(str(value))
            update = {key: bool(value) if key == "shortcutEnabled" else value}
            if key == "shortcutSequence":
                update["shortcutSequenceLabel"] = control_trigger_label(value)
            self.publish(**update, shortcutError="")
            return
        if key == "obsEnabled":
            self._obs_settings.set_enabled(bool(value))
            if self._obs is not None:
                self._obs.start() if value else self._obs.stop()
        elif key == "ndiEnabled":
            self._obs_settings.set_ndi_enabled(bool(value))
            if value:
                self._find_ndi_sources()
            self.obs_stream_config_changed.emit()
        elif key == "ndiSource":
            if not value or value not in [item["value"] for item in self._state["ndiSources"]]:
                return
            self._obs_settings.set_ndi_source(str(value))
            self.obs_stream_config_changed.emit()
        elif key in {"obsDefaultScene", "obsMediaScene"}:
            if value and value not in [item["value"] for item in self._state["obsScenes"]]:
                return
            default = str(value) if key == "obsDefaultScene" else self._state["obsDefaultScene"]
            media = str(value) if key == "obsMediaScene" else self._state["obsMediaScene"]
            self._obs_settings.set_scenes(default, media)
        elif key == "zoomEnabled" and self._state["zoomAvailable"]:
            self._zoom_settings.set_enabled(bool(value))
            self.zoom_enabled_toggled.emit(bool(value))
        elif key == "autoShareEnabled":
            self._auto_share_settings.set_enabled(bool(value))
        elif key == "autoKeysEnabled":
            self._auto_key_settings.set_enabled(bool(value))
        elif (key == "controlKeysBackground" and self._control_settings is not None
              and sys.platform == "win32"):
            self._control_settings.set_background_enabled(bool(value))
            self._control_bindings_updated()
        else:
            raise ValueError(f"Unknown or unavailable integration field: {key}")
        self.publish(**{key: value}, feedback="", feedbackKind="")
        self.refresh_runtime()

    @Slot(str)
    def invoke(self, action: str) -> None:
        if self._closed:
            return
        actions = {
            "findNdiSources": self._find_ndi_sources,
            "configureShareTarget": self._configure_share_target,
            "openAccessibility": self._open_accessibility,
            "addShortcut": self._open_shortcut,
            "addControlShortcut": self._open_control_shortcut,
            "editShareHotkey": lambda: self._open_shortcut(share=True),
            "saveShortcut": self._save_shortcut,
            "cancelShortcut": self._cancel_shortcut,
            "testRelay": self._test_relay,
            "refreshRelayPorts": self._refresh_relay_ports,
        }
        try:
            if action.startswith("editControlShortcut:"):
                self._open_control_shortcut(action.split(":", 1)[1])
            elif action.startswith("deleteControlShortcut:"):
                self._delete_control_shortcut(action.split(":", 1)[1])
            elif action.startswith("editShortcut:"):
                self._open_shortcut(action.split(":", 1)[1])
            elif action.startswith("deleteShortcut:"):
                action_id = action.split(":", 1)[1]
                self._auto_key_settings.save_actions([
                    item for item in self._auto_key_settings.actions() if item.id != action_id
                ])
                if self._state["shortcutId"] == action_id:
                    self._cancel_shortcut()
                self._refresh_shortcuts()
            elif action in actions:
                actions[action]()
            else:
                raise ValueError(f"Unknown integration action: {action}")
        except (ValueError, OSError, RuntimeError) as error:
            self.fail(str(error))

    def _save_obs_connection(self) -> None:
        if self._closed:
            return
        try:
            text = self._state["obsPort"].strip()
            port = int(text) if text else 0
            if port < 0 or port > 65535:
                raise ValueError
        except ValueError:
            self.publish(obsConnectionError=QCoreApplication.translate(
                "SettingsWidget", "Enter a valid port (1–65535)."
            ))
            return
        password = (self._state["obsPassword"] if self._password_edited
                    else self._obs_settings.password())
        try:
            self._obs_settings.set_connection(port, password)
        except (ValueError, OSError, RuntimeError) as error:
            self.publish(obsConnectionError=str(error))
            return
        self._password_edited = False
        self.publish(
            obsPassword="",
            obsConnectionError="",
            obsConnectionFeedback=QCoreApplication.translate(
                "SettingsWidget", "✓ Configuration saved — reconnecting…"
            ),
        )
        if self._obs is not None and self._obs_settings.is_enabled():
            self._obs.stop()
            if port > 0:
                self._obs.start()

    def _on_obs_state(self, state: OBSConnectionState, message: str) -> None:
        if self._closed:
            return
        self._obs_state = state
        self._obs_message = message or ""
        self._refresh_obs()

    def _on_obs_scenes(self, scenes: list) -> None:
        if self._closed:
            return
        self._scenes = list(scenes)
        self._refresh_obs()

    def _refresh_obs(self) -> None:
        scenes = _options(self._scenes + [self._obs_settings.default_scene(),
                                         self._obs_settings.media_window_scene()])
        self.publish(
            obsState=self._obs_state.name.lower(),
            obsStatus=translated_obs_status_text(self._obs_state, self._obs_message),
            obsConnected=self._obs_state == OBSConnectionState.CONNECTED,
            obsScenes=[{
                "value": "",
                "label": QCoreApplication.translate("SettingsWidget", "— Select scene —"),
            }] + scenes,
            obsMediaSceneEnabled=(self._obs_state == OBSConnectionState.CONNECTED
                                  and (MEMORIZE_PRE_MEDIA_SCENE
                                       or bool(self._obs_settings.default_scene()))),
        )

    def _find_ndi_sources(self) -> None:
        if self._state["ndiBusy"]:
            return
        if self._ndi is None:
            self._on_ndi_error(QCoreApplication.translate(
                "SettingsWidget", "NDI receiver is not available."
            ))
            return
        self._ndi_error_message = ""
        self.publish(
            ndiBusy=True,
            ndiStatus=QCoreApplication.translate(
                "SettingsWidget", "Looking for NDI sources on this network."
            ),
            ndiStatusKind="pending",
        )
        try:
            self._ndi.refresh_sources()
        except (ValueError, OSError, RuntimeError) as error:
            self._on_ndi_error(str(error))

    def _on_ndi_sources(self, sources: list) -> None:
        if self._closed:
            return
        self._ndi_result_received = True
        self._ndi_error_message = ""
        self._ndi_sources = list(dict.fromkeys(source for source in sources if source))
        # Discovery must not replace a user's stored source when it is offline.
        if (self._state["ndiBusy"] and self._ndi_sources
                and not self._obs_settings.ndi_source()):
            self._obs_settings.set_ndi_source(self._ndi_sources[0])
            self.publish(ndiSource=self._ndi_sources[0])
            self.obs_stream_config_changed.emit()
        self.publish(ndiBusy=False)
        self._refresh_ndi()

    def _on_ndi_error(self, message: str) -> None:
        if self._closed:
            return
        self._ndi_error_message = message
        self.publish(ndiBusy=False, ndiStatus=message, ndiStatusKind="error")

    def _refresh_ndi(self) -> None:
        self.publish(ndiSources=_options(self._ndi_sources + [self._obs_settings.ndi_source()]))
        if self._state["ndiBusy"]:
            self.publish(ndiStatus=QCoreApplication.translate(
                "SettingsWidget", "Looking for NDI sources on this network."
            ))
        elif self._ndi_error_message:
            self.publish(ndiStatus=self._ndi_error_message, ndiStatusKind="error")
        elif self._ndi_result_received:
            self.publish(
                ndiStatus=(
                    self.tr("%n NDI source found.", None, len(self._ndi_sources))
                    if self._ndi_sources else QCoreApplication.translate(
                        "SettingsWidget",
                        "No NDI sources found. Check that DistroAV Main Output is enabled in OBS.",
                    )
                ),
                ndiStatusKind="success" if self._ndi_sources else "empty",
            )

    def _editor_sequence(self, text: str) -> str:
        if self._state["shortcutControlMode"]:
            return canonical_control_trigger(text)
        return canonical_keyboard_shortcut(text)

    @Slot(bool)
    def setShortcutRecording(self, recording: bool) -> None:  # noqa: N802
        recording = recording and not self._closed and self._state["shortcutEditorOpen"]
        if recording != self._shortcut_recording:
            self._shortcut_recording = recording
            self.shortcut_recording_changed.emit(recording)

    def capture_controller_button(self, trigger: str) -> bool:
        """Record a controller press in the open control editor; True when consumed."""
        if (self._closed or not self._state["shortcutEditorOpen"]
                or not self._state["shortcutControlMode"]):
            return False
        self.setValue("shortcutSequence", trigger)
        self.publish(shortcutCaptureSerial=self._state["shortcutCaptureSerial"] + 1)
        return True

    @Slot(int, int)
    def captureShortcut(self, key: int, modifiers: int) -> None:  # noqa: N802
        if self._closed or not self._state["shortcutEditorOpen"]:
            return
        if key in {Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt,
                   Qt.Key.Key_Meta, Qt.Key.Key_AltGr, Qt.Key.Key_unknown}:
            return
        mask = (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
                | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier).value
        sequence = QKeySequence(key | (modifiers & mask))
        self.setValue("shortcutSequence", sequence.toString(QKeySequence.SequenceFormat.PortableText))

    def _open_shortcut(self, action_id: str = "", *, share: bool = False) -> None:
        action = next((item for item in self._auto_key_settings.actions()
                       if item.id == action_id), None)
        if action_id and action is None:
            return
        self.publish(
            shortcutEditorOpen=True, shortcutShareMode=share, shortcutControlMode=False,
            shortcutId=action_id,
            shortcutEvent=action.event if action else AUTO_KEY_EVENTS[0],
            shortcutEventLabel=auto_key_event_label(action.event) if action else "",
            shortcutSequence=(self._auto_share_settings.hotkey() if share
                              else action.sequence if action else ""),
            shortcutSequenceLabel=(self._auto_share_settings.hotkey() if share
                                   else action.sequence if action else ""),
            shortcutEnabled=action.enabled if action else True, shortcutError="",
            shortcutKind=action.kind if action else KIND_SHORTCUT,
            shortcutRelayOn=action.relay_on if action and action.is_relay else True,
            shortcutRelayPort=action.relay_port if action else "",
            relayTestStatus="", relayTestKind="",
        )
        if not share:
            self._refresh_relay_ports()

    def _cancel_shortcut(self) -> None:
        self._relay_test_id = 0  # a late test result must not reach the next editor
        control_mode = self._state["shortcutControlMode"]
        self.publish(shortcutEditorOpen=False, shortcutControlMode=False, shortcutId="",
                     shortcutSequence="", shortcutSequenceLabel="", shortcutError="")
        self.setShortcutRecording(False)
        if control_mode:
            self.control_editor_open_changed.emit(False)

    def _editor_choice_allowed(self, value: Any) -> bool:
        if self._state["shortcutControlMode"]:
            return value in {item["value"] for item in self._state.get("controlActions", [])}
        return value in available_auto_key_events(sys.platform)

    def _open_control_shortcut(self, shortcut_id: str = "") -> None:
        if self._control_settings is None:
            return
        shortcut = next((item for item in self._control_settings.shortcuts()
                         if item.id == shortcut_id), None)
        if shortcut_id and shortcut is None:
            return
        options = self._state["controlActions"]
        action = shortcut.action if shortcut else (options[0]["value"] if options else "")
        self.publish(
            shortcutEditorOpen=True, shortcutShareMode=False, shortcutControlMode=True,
            shortcutId=shortcut_id, shortcutEvent=action,
            shortcutEventLabel=self._control_label(action),
            shortcutSequence=shortcut.sequence if shortcut else "",
            shortcutSequenceLabel=control_trigger_label(shortcut.sequence) if shortcut else "",
            shortcutEnabled=shortcut.enabled if shortcut else True, shortcutError="",
        )
        self.control_editor_open_changed.emit(True)

    def _delete_control_shortcut(self, shortcut_id: str) -> None:
        if self._control_settings is None:
            return
        self._control_settings.save_shortcuts([
            item for item in self._control_settings.shortcuts() if item.id != shortcut_id
        ])
        if self._state["shortcutControlMode"] and self._state["shortcutId"] == shortcut_id:
            self._cancel_shortcut()
        self._control_bindings_updated()

    def _save_control_shortcut(self, sequence: str) -> bool:
        """Return False when the editor must stay open."""
        if self._control_settings is None:
            return True
        shortcut_id = self._state["shortcutId"]
        action = self._state["shortcutEvent"]
        shortcuts = self._control_settings.shortcuts()
        existing = next((item for item in shortcuts if item.id == shortcut_id), None)
        if shortcut_id and existing is None:
            return True
        # A binding to a deleted scene stays editable without offering it to new bindings.
        if not self._editor_choice_allowed(action) and (
            existing is None or existing.action != action
        ):
            return False
        enabled = self._state["shortcutEnabled"]
        if enabled and sequence in built_in_shortcuts():
            self.publish(shortcutError=QCoreApplication.translate(
                "SettingsWidget", "This shortcut cannot be used."
            ))
            return False
        global_keyboard = sys.platform == "win32" and self._control_settings.background_enabled()
        hotkey = windows_hotkey_for_sequence(sequence) if global_keyboard else None
        same_trigger = [
            item for item in shortcuts if item.id != shortcut_id and item.enabled
            and (canonical_control_trigger(item.sequence) == sequence
                 or hotkey is not None and windows_hotkey_for_sequence(item.sequence) == hotkey)
        ]
        available = self._control_action_available(action)
        clash = next((item for item in same_trigger if self._control_action_available(item.action)), None)
        if available and enabled and clash is not None:
            self.publish(shortcutError=QCoreApplication.translate(
                "SettingsWidget", "This shortcut already runs “{action}”."
            ).format(action=self._control_label(clash.action)))
            return False
        updated_shortcut = ControlShortcut(shortcut_id or uuid.uuid4().hex, action, sequence, enabled)
        index = shortcuts.index(existing) if existing is not None else len(shortcuts)
        if enabled and available and same_trigger:
            # Keep an explicit reassignment ahead of dormant bindings, even if
            # an undo or a later collection switch makes those available again.
            index = min(index, shortcuts.index(same_trigger[0]))
        updated = [item for item in shortcuts if item.id != shortcut_id]
        updated.insert(index, updated_shortcut)
        self._control_settings.save_shortcuts(updated)
        self._control_bindings_updated()
        return True

    def _save_shortcut(self) -> None:
        if not self._state["shortcutEditorOpen"]:
            return
        relay = (not self._state["shortcutControlMode"] and not self._state["shortcutShareMode"]
                 and self._state["shortcutKind"] == KIND_USB_RELAY)
        sequence = "" if relay else self._editor_sequence(self._state["shortcutSequence"])
        if not sequence and not relay:
            self.publish(shortcutError=QCoreApplication.translate(
                "SettingsWidget", "Press a shortcut before saving."
            ))
            return
        try:
            if self._state["shortcutControlMode"]:
                if not self._save_control_shortcut(sequence):
                    return
            elif self._state["shortcutShareMode"]:
                self._auto_share_settings.set_hotkey(sequence)
                self.publish(shareHotkey=sequence)
            else:
                action_id = self._state["shortcutId"]
                actions = self._auto_key_settings.actions()
                if action_id and not any(item.id == action_id for item in actions):
                    self._cancel_shortcut()
                    self._refresh_shortcuts()
                    return
                event = self._state["shortcutEvent"]
                # Unsupported saved actions remain editable without enabling new ones.
                existing = next((item for item in actions if item.id == action_id), None)
                if event not in available_auto_key_events(sys.platform) and (
                    existing is None or existing.event != event
                ):
                    return
                action = AutoKeyAction(
                    action_id or uuid.uuid4().hex, event, sequence,
                    self._state["shortcutEnabled"],
                    kind=KIND_USB_RELAY if relay else KIND_SHORTCUT,
                    relay_on=relay and bool(self._state["shortcutRelayOn"]),
                    relay_port=str(self._state["shortcutRelayPort"]) if relay else "",
                )
                updated = [action if item.id == action_id else item for item in actions]
                if not action_id:
                    updated.append(action)
                self._auto_key_settings.save_actions(updated)
        except (ValueError, OSError, RuntimeError) as error:
            self.publish(shortcutError=str(error))
            return
        control_mode = self._state["shortcutControlMode"]
        self._cancel_shortcut()
        if not control_mode:
            self._refresh_shortcuts()

    def bind_control_shortcut_runtime(
        self, refresh_registrations: Callable[[], dict[str, str]], *, gamepad_available: bool,
    ) -> None:
        self._refresh_control_registrations = refresh_registrations
        self.publish(controlGamepadAvailable=gamepad_available)

    def _control_bindings_updated(self) -> None:
        if self._refresh_control_registrations is not None:
            self._control_status = self._refresh_control_registrations()
        self._refresh_control_shortcuts()

    def set_control_scenes(self, collection_id: str, scenes: list[tuple[str, str]]) -> None:
        """Publish the confirmed collection and its scenes to the editor."""
        if self._closed:
            return
        names = dict(scenes)
        targets_changed = (collection_id != self._control_collection_id
                           or names.keys() != self._control_scenes.keys())
        if targets_changed or list(names.items()) != list(self._control_scenes.items()):
            self._control_collection_id = collection_id
            self._control_scenes = names
            if targets_changed:
                self._control_bindings_updated()
            else:
                self._refresh_control_shortcuts()

    def set_control_shortcut_status(self, status: dict) -> None:
        if self._closed:
            return
        self._control_status = dict(status or {})
        self._refresh_control_shortcuts()

    def _control_label(self, action: str) -> str:
        return control_action_label(action, self._control_collection_id, self._control_scenes)

    def _control_action_available(self, action: str) -> bool:
        ref = parse_control_action(action)
        return ref is not None and ref.available_in(self._control_collection_id, self._control_scenes)

    def _control_status_text(self, shortcut: ControlShortcut, action_available: bool) -> str:
        if not action_available:
            return QCoreApplication.translate(
                "SettingsWidget", "This action is no longer available."
            )
        if not shortcut.enabled:
            return ""
        texts = {
            "background": QCoreApplication.translate(
                "SettingsWidget", "Works even when another app is in front."
            ),
            "controller": QCoreApplication.translate(
                "SettingsWidget", "Works from the controller, even when another app is in front."
            ),
            "focused": QCoreApplication.translate(
                "SettingsWidget", "Works while a Solin window is active."
            ),
            "conflict": QCoreApplication.translate(
                "SettingsWidget",
                "Another app already uses this shortcut, so it works only while a Solin "
                "window is active.",
            ),
            "duplicate": QCoreApplication.translate(
                "SettingsWidget", "Another control shortcut already uses this key."
            ),
            "invalid": QCoreApplication.translate(
                "SettingsWidget", "This shortcut cannot be used."
            ),
            "unavailable": QCoreApplication.translate("ScenesEditorView", "Unavailable"),
        }
        return texts.get(self._control_status.get(shortcut.id, ""), "")

    def _refresh_control_shortcuts(self) -> None:
        if self._control_settings is None:
            self.publish(controlShortcuts=[], controlActions=[])
            return
        rows = []
        shortcuts = self._control_settings.shortcuts()
        for item in shortcuts:
            action_available = self._control_action_available(item.action)
            rows.append(dict(
                item.to_dict(),
                eventLabel=self._control_label(item.action),
                sequence=control_trigger_label(item.sequence),
                available=action_available and self._control_status.get(item.id) not in {
                    "unavailable", "invalid", "duplicate",
                },
                statusText=self._control_status_text(item, action_available),
                editAction="editControlShortcut:" + item.id,
                deleteAction="deleteControlShortcut:" + item.id,
            ))
        update: dict[str, Any] = {
            "controlShortcuts": rows,
            "controlActions": control_action_options(self._control_collection_id, self._control_scenes.items()),
            # Only keyboard keys need the background choice; controllers always work.
            "controlKeysBackgroundAvailable": sys.platform == "win32" and any(
                not is_gamepad_trigger(item.sequence) for item in shortcuts
            ),
        }
        if self._state.get("shortcutControlMode"):
            update["shortcutEventLabel"] = self._control_label(self._state["shortcutEvent"])
        self.publish(**update)

    def _refresh_shortcuts(self) -> None:
        available = available_auto_key_events(sys.platform)
        self.publish(
            shortcuts=[
                dict(item.to_dict(), eventLabel=auto_key_event_label(item.event),
                     actionLabel=self._action_label(item),
                     available=item.event in available)
                for item in self._auto_key_settings.actions()
            ],
            actionKinds=[
                {"value": KIND_SHORTCUT, "label": QCoreApplication.translate(
                    "SettingsWidget", "Keyboard shortcut")},
                {"value": KIND_USB_RELAY, "label": QCoreApplication.translate(
                    "SettingsWidget", "USB relay (LCUS-1)")},
            ],
            relayStates=[
                {"value": True, "label": QCoreApplication.translate(
                    "SettingsWidget", "Turn the relay on")},
                {"value": False, "label": QCoreApplication.translate(
                    "SettingsWidget", "Turn the relay off")},
            ],
            shortcutEvents=[{"value": event, "label": auto_key_event_label(event)}
                            for event in available],
            shortcutUnavailableReason=QCoreApplication.translate(
                "SettingsWidget", "Available only on Windows."
            ),
            shortcutEventLabel=auto_key_event_label(self._state["shortcutEvent"]),
        )

    @staticmethod
    def _action_label(action: AutoKeyAction) -> str:
        if not action.is_relay:
            return action.sequence
        label = (QCoreApplication.translate("SettingsWidget", "USB relay on")
                 if action.relay_on else
                 QCoreApplication.translate("SettingsWidget", "USB relay off"))
        return f"{label} ({action.relay_port})" if action.relay_port else label

    def _refresh_relay_ports(self) -> None:
        if not self._state["shortcutEditorOpen"]:
            return
        try:
            ports = self._relay_port_lister()
        except (OSError, RuntimeError):
            ports = []
        options = [{"value": "", "label": QCoreApplication.translate(
            "SettingsWidget", "Automatic (the connected LCUS-1)")}]
        for port in ports:
            details = port.description or ""
            if port.is_lcus:
                details = "LCUS-1" if not details else f"LCUS-1 · {details}"
            options.append({"value": port.name,
                            "label": f"{port.name} · {details}" if details else port.name})
        saved = self._state["shortcutRelayPort"]
        if saved and all(item["value"] != saved for item in options):
            options.append({"value": saved, "label": QCoreApplication.translate(
                "SettingsWidget", "{port} (not connected)").format(port=saved)})
        self.publish(relayPorts=options)

    def _test_relay(self) -> None:
        if not self._state["shortcutEditorOpen"] or self._state["shortcutKind"] != KIND_USB_RELAY:
            return
        if self._relay is None:
            self._relay = UsbRelayController(self)
            self._connect(self._relay.finished, self._on_relay_finished)
        self._relay_test_id = self._relay.set_state(
            str(self._state["shortcutRelayPort"]), bool(self._state["shortcutRelayOn"]),
        )
        self.publish(relayTestKind="busy", relayTestStatus=QCoreApplication.translate(
            "SettingsWidget", "Sending…"))

    def _on_relay_finished(self, request_id: int, error: object) -> None:
        if self._closed or request_id != self._relay_test_id:
            return
        self._relay_test_id = 0
        if error is None:
            self.publish(relayTestKind="ok", relayTestStatus=QCoreApplication.translate(
                "SettingsWidget", "Command sent to the relay."))
        else:
            self.publish(relayTestKind="error", relayTestStatus=relay_error_text(error))
        self._refresh_relay_ports()

    def _configure_share_target(self) -> None:
        if self._overlay is not None:
            self._overlay.raise_()
            self._overlay.activateWindow()
            return
        x, y = self._auto_share_settings.click_position()
        self._overlay = self._target_picker_factory(current_x=x, current_y=y, parent=None)
        self._overlay.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._overlay.position_picked.connect(self._on_share_position)
        self._overlay.destroyed.connect(self._on_overlay_closed)
        self.publish(shareTargetBusy=True)
        self._overlay.show_overlay()

    def _on_share_position(self, x: int, y: int) -> None:
        if self._closed:
            return
        try:
            self._auto_share_settings.set_click_position(x, y)
        except (ValueError, OSError, RuntimeError) as error:
            self.fail(str(error))
            return
        self.refresh_runtime()

    def _on_overlay_closed(self) -> None:
        self._overlay = None
        if not self._closed:
            self.publish(shareTargetBusy=False)

    def _open_accessibility(self) -> None:
        if sys.platform != "darwin":
            return
        QDesktopServices.openUrl(QUrl(
            "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"))
        self._permission_timer.start()

    def refresh_runtime(self) -> None:
        if self._closed:
            return
        required = sys.platform == "darwin"
        trusted = bool(self._accessibility_trusted()) if required else True
        configured = self._auto_share_settings.has_click_position()
        self.publish(
            shareTargetConfigured=configured,
            shareTargetStatus=(
                QCoreApplication.translate("SettingsWidget", "Configured")
                if configured else
                QCoreApplication.translate("SettingsWidget", "Not configured")
            ),
            accessibilityRequired=required, accessibilityTrusted=trusted,
            accessibilityStatus=(
                QCoreApplication.translate(
                    "SettingsWidget", "Solin can send the automatic click."
                ) if trusted else QCoreApplication.translate(
                    "SettingsWidget",
                    "Allow Solin in macOS Accessibility so automatic clicks can work.",
                )
            ),
        )
        self._refresh_obs()

    def refresh_language(self) -> None:
        if self._closed:
            return
        self.refresh_runtime()
        self._refresh_ndi()
        self._refresh_shortcuts()
        self._refresh_control_shortcuts()

    def cleanup(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._refresh_control_registrations = None
        self._obs_save_timer.stop()
        self._permission_timer.stop()
        for signal, callback in self._connections:
            signal.disconnect(callback)
        self._connections.clear()
        if self._overlay is not None:
            self._overlay.close()
            self._overlay = None
        self._cancel_shortcut()
        self.publish(obsPassword="")
        if self._relay is not None and self._relay.parent() is self:
            self._relay.shutdown()
