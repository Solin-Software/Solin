from __future__ import annotations

import sys
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication, QStyle

from solin.ui import motion


def test_prefers_reduced_motion_reads_windows_client_area_animation(monkeypatch) -> None:
    def fake_spi(value: int, *, ok: int = 1):
        def call(_action, _ui_param, out_ptr, _win_ini):
            out_ptr._obj.value = value
            return ok

        return call

    monkeypatch.setattr(motion, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(motion, "_windows_system_parameters_info", lambda: fake_spi(0))
    assert motion.prefers_reduced_motion() is True

    monkeypatch.setattr(motion, "_windows_system_parameters_info", lambda: fake_spi(1))
    assert motion.prefers_reduced_motion() is False


def test_prefers_reduced_motion_reads_macos_accessibility_setting(monkeypatch) -> None:
    state = {"reduce": True}

    class FakeWorkspace:
        @staticmethod
        def sharedWorkspace():
            return SimpleNamespace(accessibilityDisplayShouldReduceMotion=lambda: state["reduce"])

    monkeypatch.setattr(motion, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(NSWorkspace=FakeWorkspace))
    assert motion.prefers_reduced_motion() is True

    state["reduce"] = False
    assert motion.prefers_reduced_motion() is False


def test_prefers_reduced_motion_falls_back_to_qt_style_hint(monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)

    monkeypatch.setattr(motion, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(
        QApplication,
        "style",
        lambda: SimpleNamespace(
            styleHint=lambda hint: 0 if hint == QStyle.StyleHint.SH_Widget_Animation_Duration else 1
        ),
    )
    assert motion.prefers_reduced_motion() is True

    monkeypatch.setattr(
        QApplication,
        "style",
        lambda: SimpleNamespace(
            styleHint=lambda hint: (
                200 if hint == QStyle.StyleHint.SH_Widget_Animation_Duration else 0
            )
        ),
    )
    assert motion.prefers_reduced_motion() is False
