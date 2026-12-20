from __future__ import annotations

import json
import os
import sys

import pytest

from solin.core.integrations.automation.auto_key_actions import (
    EVENT_MEDIA_ENDED,
    EVENT_MEDIA_STARTED,
    KIND_USB_RELAY,
    AutoKeyAction,
    parse_actions,
    serialize_actions,
)
from solin.core.integrations.automation.usb_relay import (
    RelayError,
    RelayErrorKind,
    RelayPortInfo,
    UsbRelayController,
    lcus_command,
    resolve_relay_port,
    write_relay_command,
)
from tests._qt import wait_until


def test_lcus_commands_match_the_board_protocol():
    assert lcus_command(True) == bytes.fromhex("A00101A2")
    assert lcus_command(False) == bytes.fromhex("A00100A1")
    assert lcus_command(True, channel=2) == bytes.fromhex("A00201A3")
    with pytest.raises(ValueError):
        lcus_command(True, channel=0)


def _port(name: str, lcus: bool = True) -> RelayPortInfo:
    return RelayPortInfo(name, "USB-SERIAL CH340" if lcus else "Other", lcus)


def test_automatic_port_uses_the_only_lcus_board():
    assert resolve_relay_port("", [_port("COM7", lcus=False), _port("COM3")]) == "COM3"


@pytest.mark.parametrize(("saved", "ports", "kind"), [
    ("", [], RelayErrorKind.NOT_FOUND),
    ("", [_port("COM7", lcus=False)], RelayErrorKind.NOT_FOUND),
    ("", [_port("COM3"), _port("COM4")], RelayErrorKind.SEVERAL_FOUND),
    ("COM9", [_port("COM3")], RelayErrorKind.PORT_MISSING),
])
def test_port_resolution_explains_why_no_port_is_used(saved, ports, kind):
    with pytest.raises(RelayError) as error:
        resolve_relay_port(saved, ports)
    assert error.value.kind is kind


def test_a_chosen_port_is_used_even_when_it_is_not_an_lcus_board():
    assert resolve_relay_port("COM7", [_port("COM7", lcus=False), _port("COM3")]) == "COM7"


def test_relay_actions_roundtrip_and_shortcuts_keep_their_saved_shape():
    relay = AutoKeyAction("light-off", EVENT_MEDIA_STARTED, kind=KIND_USB_RELAY,
                          relay_on=True, relay_port="COM3")
    shortcut = AutoKeyAction("keys", EVENT_MEDIA_ENDED, "Ctrl+1")
    raw = serialize_actions([relay, shortcut])
    assert parse_actions(raw) == [relay, shortcut]
    saved = json.loads(raw)
    assert saved[1] == {"id": "keys", "event": EVENT_MEDIA_ENDED,
                        "sequence": "Ctrl+1", "enabled": True}
    # Older versions require a key sequence, so they skip relay actions.
    assert saved[0]["sequence"] == ""


def test_unknown_action_kinds_are_dropped():
    raw = json.dumps([{"id": "x", "event": EVENT_MEDIA_STARTED, "kind": "smoke-machine"}])
    assert parse_actions(raw) == []


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="needs a pseudo-terminal")
def test_commands_are_written_to_the_serial_port():
    controller_side, device_side = os.openpty()
    try:
        write_relay_command(os.ttyname(device_side), lcus_command(True))
        assert os.read(controller_side, 16) == lcus_command(True)
    finally:
        os.close(controller_side)
        os.close(device_side)


def test_a_missing_port_reports_an_open_failure():
    missing = "COM250" if sys.platform == "win32" else "/dev/solin-no-such-relay"
    with pytest.raises(RelayError) as error:
        write_relay_command(missing, lcus_command(True))
    assert error.value.kind is RelayErrorKind.OPEN_FAILED
    assert error.value.port == missing


def test_controller_runs_commands_in_order_and_reports_each(qt_object_owner):
    calls = []

    def switch(port: str, on: bool) -> str:
        calls.append((port, on))
        if port == "broken":
            raise RelayError(RelayErrorKind.PERMISSION, port)
        return port or "COM3"

    controller = UsbRelayController(qt_object_owner, switch=switch)
    results = []
    controller.finished.connect(lambda request_id, error: results.append((request_id, error)))
    first = controller.set_state("", True)
    second = controller.set_state("broken", False)
    third = controller.set_state("COM4", False)
    assert controller.shutdown(3000) is True
    wait_until(lambda: len(results) == 3, description="every relay result arrives")

    assert calls == [("", True), ("broken", False), ("COM4", False)]
    assert [request_id for request_id, _error in results] == [first, second, third]
    assert results[0][1] is None and results[2][1] is None
    assert results[1][1].kind is RelayErrorKind.PERMISSION
    # A controller can start again after shutting down.
    controller.set_state("", True)
    assert controller.shutdown(3000) is True
