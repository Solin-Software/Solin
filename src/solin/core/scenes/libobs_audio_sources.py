"""Audio capture sources (microphone + system audio) for the libobs sidecar.

The recorder encodes the recording track (track 1) of libobs' audio output. Any
source placed on a global output channel is summed into the tracks its
``audio_mixers`` select, so this module turns the app's per-recording audio *selection*
(a microphone + a system-audio choice) into libobs capture sources routed onto
their own channels, on the recording track only. The Windows DirectShow virtual
camera receives video only.

Media is not mixed in directly: media sources are monitor-only with no mixer
tracks, so it reaches the recording exactly once — through the system-audio
capture of the speakers it plays on.

Two selections are handled, each an :class:`AudioDeviceSelection` reduced to its
wire form ``{"mode", "device_id"}`` (see ``recording.py``):

* **microphone** — an audio input device via WASAPI, PulseAudio, ALSA or Core Audio.
* **system_audio** — an audio output monitor via WASAPI, PulseAudio or the native
  macOS source, which uses ScreenCaptureKit on macOS 13 through 14.1.

Selection modes: ``system_default`` binds libobs' ``"default"`` device sentinel,
``device`` binds the named ``device_id``, and ``none`` removes the capture. The
sources are created only while a selection asks for them and are torn down when
the selection clears or recording stops, so an unselected microphone is never
left live.

When a selection names a device that is no longer present (or the capture source
cannot be created), :meth:`apply` reports a ``device_unavailable`` warning for
that slot so the sidecar can surface it to the app without interrupting the
recording.

Discovery (:meth:`list_devices`) enumerates the real devices behind each capture
kind via libobs source *properties*; the synthetic ``default`` / ``__custom__``
entries are dropped because ``system_default`` already expresses "the default".
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from typing import Any

from solin.core.media.obs_runtime import RECORDING_AUDIO_MIXERS, ObsRuntime
from solin.core.scenes.macos_recording_permissions import microphone_access

log = logging.getLogger(__name__)

# libobs' sentinel device id for "follow the OS default device".
_DEFAULT_DEVICE_ID = "default"
# Property list entries that are not real, selectable devices.
_SYNTHETIC_DEVICE_IDS = frozenset({"default", "__custom__"})
# Warning surfaced when a selected device is missing or its capture won't start.
_DEVICE_UNAVAILABLE = "device_unavailable"
_PERMISSION_DENIED = "permission_denied"
_CAPTURE_PENDING = "capture_pending"
_DEVICE_RECOVERING = "device_recovering"
_MACOS_MICROPHONE = "coreaudio_input_capture"
_MACOS_SYSTEM_AUDIO = "solin_macos_output_capture"
# Client-side caps mirrored so we never overflow the wire contract.
_MAX_DEVICES = 64
_MAX_DEVICE_ID = 1024
_MAX_DEVICE_NAME = 512


def _sanitize(text: str, maximum: int) -> str:
    """Drop control characters the wire contract rejects, then length-bound.

    The client's ``require_text`` / ``_bounded_text`` reject any character with
    ``ord < 32`` or ``ord == 127``; a real device name can legitimately carry a
    tab or other control char, and one bad name would otherwise fail the *whole*
    device list. Stripping keeps the rest of the list valid.
    """
    cleaned = "".join(ch for ch in text if 32 <= ord(ch) != 127)
    return cleaned[:maximum]


@dataclass(frozen=True)
class _CaptureSpec:
    """A capture direction and the obs source kinds that provide it, best first."""

    direction: str  # "input" | "output"
    kinds: tuple[str, ...]


# Only registered kinds participate. On Linux, PulseAudio takes precedence over ALSA.
_MICROPHONE = _CaptureSpec(
    direction="input",
    kinds=("wasapi_input_capture", "pulse_input_capture", "alsa_input_capture", _MACOS_MICROPHONE),
)
_SYSTEM_AUDIO = _CaptureSpec(
    direction="output",
    kinds=("wasapi_output_capture", "pulse_output_capture", _MACOS_SYSTEM_AUDIO),
)


@dataclass
class _SlotState:
    """The live capture source for one selection slot (mic or system audio)."""

    source: Any = None
    channel: int | None = None
    signature: tuple[str, str] | None = None  # (kind, device_id) currently bound


class LibobsAudioMixer:
    """Owns the microphone + system-audio capture sources feeding the main mix."""

    def __init__(self, runtime: Any) -> None:
        self._runtime = runtime
        self._microphone = _SlotState()
        self._system_audio = _SlotState()
        self._generation = 0

    # ── discovery ─────────────────────────────────────────────────────────

    def available(self) -> tuple[bool, bool]:
        """(microphone_supported, system_audio_supported) for the capabilities."""
        registered = self._registered_source_types() or set()
        return (
            self._resolve_kind(_MICROPHONE, registered) is not None,
            self._resolve_kind(_SYSTEM_AUDIO, registered) is not None,
        )

    def list_devices(self) -> dict[str, object]:
        """Build the ``audio_device_list`` payload (input + output devices)."""
        registered = self._registered_source_types() or set()
        devices: list[dict[str, object]] = []
        seen: set[tuple[str, str]] = set()
        for spec in (_MICROPHONE, _SYSTEM_AUDIO):
            kind = self._resolve_kind(spec, registered)
            if kind is None:
                continue
            try:
                raw = self._raw_devices(kind)
            except Exception:  # noqa: BLE001 - properties/libobs boundary
                log.warning("could not enumerate %s devices", kind, exc_info=True)
                continue
            for raw_id, raw_name in raw:
                device_id = _sanitize(raw_id, _MAX_DEVICE_ID)
                if not device_id or device_id in _SYNTHETIC_DEVICE_IDS:
                    continue  # the "default"/custom pseudo-entries are not real devices
                key = (spec.direction, device_id)
                if key in seen:
                    continue  # duplicate (direction, device_id) would fail the client
                seen.add(key)
                display_name = _sanitize(raw_name, _MAX_DEVICE_NAME) or device_id
                devices.append(
                    {
                        "device_id": device_id,
                        "display_name": display_name,
                        "direction": spec.direction,
                        "is_default": False,
                    }
                )
        if len(devices) > _MAX_DEVICES:
            log.warning(
                "audio device list truncated from %d to %d", len(devices), _MAX_DEVICES
            )
            devices = devices[:_MAX_DEVICES]
        self._generation += 1
        return {
            "supported": True,
            "ready": True,
            "generation": self._generation,
            "devices": devices,
            "error_code": "",
        }

    def _raw_devices(self, kind: str) -> list[tuple[str, str]]:
        """(device_id, display_name) pairs from a capture kind's device_id list."""
        ob = self._runtime.ob
        properties = ob.Properties.from_source_id(kind)
        if properties is None:
            return []
        out: list[tuple[str, str]] = []
        try:
            prop = properties.get("device_id") or properties.get("device")
            items = list(getattr(prop, "items", None) or []) if prop is not None else []
            for item in items:
                out.append(
                    (
                        str(getattr(item, "value", "") or ""),
                        str(getattr(item, "name", "") or ""),
                    )
                )
        finally:
            try:
                properties.release()
            except Exception:  # noqa: BLE001 - best-effort release
                log.debug("audio properties release errored", exc_info=True)
        return out

    # ── selection ─────────────────────────────────────────────────────────

    def apply(self, microphone: dict | None, system_audio: dict | None) -> dict[str, str]:
        """Reconcile both capture sources; return per-slot warnings ("" if fine).

        Keys ``microphone`` / ``system_audio`` map to ``""`` (bound / removed) or
        ``"device_unavailable"`` (a named device is missing or its capture failed).
        """
        registered = self._registered_source_types()
        return {
            "microphone": self._apply_slot(
                self._microphone, _MICROPHONE, microphone, registered
            ),
            "system_audio": self._apply_slot(
                self._system_audio, _SYSTEM_AUDIO, system_audio, registered
            ),
        }

    def _apply_slot(
        self,
        state: _SlotState,
        spec: _CaptureSpec,
        record: dict | None,
        registered: set[str] | None,
    ) -> str:
        record = record or {}
        mode = str(record.get("mode") or "system_default")
        if mode == "none":
            self._teardown_slot(state)
            return ""
        if mode == "device":
            device_id = str(record.get("device_id") or "") or _DEFAULT_DEVICE_ID
        else:  # system_default (or an unknown mode — fail safe to the default device)
            device_id = _DEFAULT_DEVICE_ID

        if registered is None:
            # Enumeration failed transiently: never tear down a live capture over a
            # momentary hiccup. Keep whatever is bound; treat as "no kinds" only if
            # nothing is bound yet.
            if state.source is not None:
                return ""
            registered = set()
        kind = self._resolve_kind(spec, registered)
        if kind is None:
            self._teardown_slot(state)
            return _DEVICE_UNAVAILABLE if mode == "device" or sys.platform == "darwin" else ""

        if kind == _MACOS_MICROPHONE and microphone_access() != "granted":
            self._teardown_slot(state)
            return _PERMISSION_DENIED

        warning = ""
        # The macOS backend resolves the UID itself on its bounded startup path.
        if kind != _MACOS_SYSTEM_AUDIO and mode == "device" and not self._device_exists(kind, device_id):
            warning = _DEVICE_UNAVAILABLE  # selected device is gone; bind anyway (silence)

        signature = (kind, device_id)
        if state.source is not None and state.signature == signature:
            if kind == _MACOS_SYSTEM_AUDIO:
                return self._macos_capture_warning(self._macos_capture_status(state.source))
            return warning

        self._teardown_slot(state)
        ob = self._runtime.ob
        try:
            source = ob.Source.create(
                kind, f"solin-audio-{spec.direction}", {"device_id": device_id}
            )
        except Exception:  # noqa: BLE001 - source-creation / plugin boundary
            log.warning("could not create %s (%s)", kind, device_id, exc_info=True)
            return _DEVICE_UNAVAILABLE
        if source is None:
            return _DEVICE_UNAVAILABLE

        if kind == _MACOS_SYSTEM_AUDIO:
            status = self._macos_capture_status(source)
            warning = self._macos_capture_warning(status)
            if status not in ("", _CAPTURE_PENDING, _DEVICE_RECOVERING):
                self._release_capture(source, kind)
                return warning

        channel: int | None = None
        try:
            # Keep capture off the hosted-meeting track. OBS monitoring
            # deduplicates monitored sources on tracks shared with output capture.
            source.audio_mixers = RECORDING_AUDIO_MIXERS
            channel = self._runtime.acquire_channel()
            self._runtime.set_channel_source(channel, source)
        except Exception:  # noqa: BLE001 - channel routing boundary
            log.warning("could not route %s onto an output channel", kind, exc_info=True)
            self._release_capture(source, kind, channel)
            return _DEVICE_UNAVAILABLE
        state.source = source
        state.channel = channel
        state.signature = signature
        return warning

    def system_audio_warning(self) -> str | None:
        state = self._system_audio
        if state.source is None or state.signature is None or state.signature[0] != _MACOS_SYSTEM_AUDIO:
            return None
        return self._macos_capture_warning(self._macos_capture_status(state.source))

    @staticmethod
    def _macos_capture_status(source: Any) -> str:
        try:
            return ObsRuntime.recording_audio_capture_status(source)
        except Exception:  # noqa: BLE001 - native source properties boundary
            log.warning("could not read macOS capture status", exc_info=True)
        return _DEVICE_UNAVAILABLE

    @staticmethod
    def _macos_capture_warning(status: str) -> str:
        return _DEVICE_UNAVAILABLE if status == _DEVICE_RECOVERING else status

    def _device_exists(self, kind: str, device_id: str) -> bool:
        if device_id == _DEFAULT_DEVICE_ID:
            return True
        try:
            return any(value == device_id for value, _name in self._raw_devices(kind))
        except Exception:  # noqa: BLE001 - can't verify → assume present, don't false-warn
            log.debug("could not verify device %s for %s", device_id, kind, exc_info=True)
            return True

    def _teardown_slot(self, state: _SlotState) -> None:
        source, channel, signature = state.source, state.channel, state.signature
        state.source = None
        state.channel = None
        state.signature = None
        if source is not None:
            self._release_capture(source, signature[0] if signature else "", channel)

    def _release_capture(self, source: Any, kind: str, channel: int | None = None) -> None:
        if kind == _MACOS_SYSTEM_AUDIO:
            try:
                self._runtime.stop_recording_audio_capture(source)
            except Exception:  # noqa: BLE001 - native source boundary
                log.warning("could not stop macOS audio capture", exc_info=True)
        if channel is not None:
            try:
                self._runtime.release_channel(channel)
            except Exception:  # noqa: BLE001 - channel boundary
                log.debug("audio channel release errored", exc_info=True)
        try:
            source.release()
        except Exception:  # noqa: BLE001 - best-effort cleanup
            log.debug("audio source release errored", exc_info=True)

    def clear(self) -> None:
        """Remove both capture sources (e.g. when recording stops)."""
        self._teardown_slot(self._microphone)
        self._teardown_slot(self._system_audio)

    def shutdown(self) -> None:
        self.clear()

    # ── helpers ───────────────────────────────────────────────────────────

    def _registered_source_types(self) -> set[str] | None:
        """Registered obs source kinds, or ``None`` if enumeration failed."""
        try:
            return set(self._runtime.ob.enum_source_types())
        except Exception:  # noqa: BLE001 - enumeration boundary
            log.debug("could not enumerate source types", exc_info=True)
            return None

    @staticmethod
    def _resolve_kind(spec: _CaptureSpec, registered: set[str]) -> str | None:
        for kind in spec.kinds:
            if kind in registered:
                return kind
        return None
