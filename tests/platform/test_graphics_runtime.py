"""The packaged graphics probe must fail closed outside known hardware limitations."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from solin import bootstrap
from solin.platform import graphics
from solin.platform.graphics import _missing_egl, _unsupported
from tests.e2e._runtime import verify_window_capture


@pytest.mark.parametrize(
    ("platform", "qt", "override", "expected"),
    [
        ("win32", "6.12.1", None, "1"),
        ("win32", "6.12.1", "0", "0"),
        ("win32", "6.12.2", None, None),
        ("darwin", "6.12.1", None, None),
    ],
)
def test_dxgi_workaround_is_temporary_and_respects_override(monkeypatch, platform, qt, override, expected):
    key = "QT_D3D_NO_VBLANK_THREAD"
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(bootstrap, "qVersion", lambda: qt)
    monkeypatch.setattr(os, "environ", {} if override is None else {key: override})
    bootstrap.configure_graphics()
    assert os.getenv(key) == expected


def test_linux_requires_both_ends_of_the_texture_exchange():
    available = {
        "EGL_EXT_image_dma_buf_import",
        "EGL_ANDROID_native_fence_sync",
        "EGL_MESA_image_dma_buf_export",
        "EGL_KHR_gl_texture_2D_image",
    }
    assert not _missing_egl(available)
    for capability in available:
        assert capability in _missing_egl(available - {capability})


@pytest.mark.parametrize(
    ("platform", "api"),
    [("darwin", "Metal"), ("win32", "Direct3D11"), ("linux", "OpenGL")],
)
def test_native_graphics_cannot_skip_for_unknown_devices(platform: str, api: str):
    assert not _unsupported(platform, api, 0, 0)
    with pytest.raises(RuntimeError):
        _unsupported(platform, "Software", 0, 0)


def test_only_known_software_adapter_is_exempt_on_windows():
    assert _unsupported("win32", "Direct3D11", 0x1414, 0x008C)
    assert not _unsupported("win32", "Direct3D11", 0x1414, 0xFFFF)


def test_macos_fallback_does_not_hide_a_misconfigured_renderer(monkeypatch):
    monkeypatch.setattr(graphics, "_has_metal", lambda: False)
    assert _unsupported("darwin", "OpenGL", 0, 0)
    monkeypatch.setattr(graphics, "_has_metal", lambda: True)
    with pytest.raises(RuntimeError):
        _unsupported("darwin", "OpenGL", 0, 0)


def test_invalid_probe_arguments_never_enter_a_user_session(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["Solin", "--verify-graphics-runtime", str(tmp_path)])
    monkeypatch.setattr(bootstrap, "QGuiApplication", lambda *_: pytest.fail("Opened the desktop"))
    assert bootstrap.main() == 2


@pytest.mark.skipif(os.getenv("SOLIN_TEST_GPU") != "1", reason="Requires native graphics and media runtime")
def test_window_capture_reaches_qml_and_reconnects(tmp_path: Path):
    verify_window_capture([sys.executable, "-m", "solin"], tmp_path, os.environ.copy())
    assert not list(tmp_path.rglob("solin.sqlite3"))


@pytest.mark.skipif(os.getenv("SOLIN_TEST_GPU") != "1", reason="Requires native graphics and media runtime")
@pytest.mark.parametrize("damaged", [False, True])
def test_real_video_and_live_frame_delivery(tmp_path: Path, damaged: bool):
    video = Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"
    if damaged:
        video = tmp_path / "damaged.mp4"
        video.write_bytes(b"invalid video")
    result = subprocess.run(
        [sys.executable, "-m", "solin", "--verify-graphics-runtime", str(video)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    report = json.loads(result.stdout)
    if damaged:
        assert result.returncode == 1 and report["status"] == "failed", report
        assert report["reason"]
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert report["status"] == "passed", report
    assert report["device"] and report["renderer"]
    assert not list(tmp_path.rglob("solin.sqlite3"))
