"""Stable window identities at the native inventory boundary."""

import json

import pytest

from solin.core.scenes import windows


def test_native_macos_json_normalizes_escaping_without_changing_identity():
    raw = r'[ "\/Applications\/My Editor", "  R\u00e9sum\u00e9: \"A\/B\" \ud83c\udfac  " ]'
    identity = ("/Applications/My Editor", '  Résumé: "A/B" 🎬  ')
    target = windows.window_selector("macos", raw)
    assert target == windows.mac_target(*identity)
    assert json.loads(target) == list(identity)
    assert windows.parse_mac_target(raw) == windows.parse_mac_target(target) == identity
    assert windows.window_selector("macos", target) == target


def test_macos_target_budget_accounts_for_json_escaping():
    application = "org.example.Editor"
    title = '"' * 4096
    assert windows.mac_target(application, title) == ""
    assert windows.parse_mac_target(json.dumps([application, title])) is None


@pytest.mark.parametrize(
    "application,title",
    [
        ("", "Report"),
        ("   ", "Report"),
        ("42", "Report"),
        ("org..Editor", "Report"),
        ("bin/editor", "Report"),
        ("/", "Report"),
        ("/bin/../editor", "Report"),
        ("org.example.\x00Editor", "Report"),
        ("org.example.Editor", ""),
        ("org.example.Editor", "   "),
        ("org.example.Editor", "Report\n"),
        ("org.example.Editor", "bad\ud800"),
        ("org.example.Editor", "x" * 8192),
        (42, "Report"),
        ("org.example.Editor", []),
    ],
)
def test_invalid_macos_identity_cannot_be_built_or_imported(application, title):
    assert windows.mac_target(application, title) == ""
    raw = json.dumps([application, title])
    assert windows.parse_mac_target(raw) is None
    assert windows.window_selector("macos", raw) == ""


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        "42",
        "{}",
        '["org.example.Editor"]',
        '["org.example.Editor","Report",42]',
        '["org.example.Editor","Report"] trailing',
        "[" * 2000 + "]" * 2000,
    ],
)
def test_malformed_macos_inventory_is_ignored(raw):
    assert windows.parse_mac_target(raw) is None
    assert windows.window_selector("macos", raw) == ""
