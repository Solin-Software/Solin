"""Exercise the full worker and handoff with disposable files and a loopback origin."""

import os
import sys
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from PySide6.QtGui import QGuiApplication

from solin.core.releases.compatibility import ReleaseTarget
from solin.core.releases.manifest import REQUIRED_ASSETS, ReleaseAsset, asset_filename
from solin.core.releases.version import ReleaseVersion
from solin.core.updates import download, installer, windows
from solin.core.updates.policy import UpdateAction, UpdateInfo
from tests.support.media_http import Resource, origin
from tests.support.qt import dispose
from tests.support.signals import wait_until

_DATA = b"package"


def offer(platform: str, action: UpdateAction) -> UpdateInfo:
    version = ReleaseVersion.parse("26.38.0b1")
    assert version
    key = next(key for key in REQUIRED_ASSETS if key[:2] == (platform, "x86_64"))
    asset = ReleaseAsset(
        *key, asset_filename(version, *key), len(_DATA), sha256(_DATA).hexdigest(), REQUIRED_ASSETS[key][1]
    )
    return UpdateInfo(action, version, asset, asset.download_url(version.tag))


@pytest.fixture
def transfer(tmp_path, monkeypatch):
    _app = QGuiApplication.instance() or QGuiApplication([])
    resource = Resource(_DATA)
    opened = []
    progress = []
    errors = []
    cancelled = []
    ready = []
    done = []
    with origin({"/asset": resource}) as host:

        async def response(session, url):
            return await session.get(host + "/asset")

        monkeypatch.setattr(download, "release_response", response)
        monkeypatch.setattr(
            installer.QDesktopServices, "openUrl", lambda url: opened.append(Path(url.toLocalFile())) or True
        )
        job = installer.UpdateInstaller(directory=tmp_path)
        job.progress.connect(progress.append)
        job.failed.connect(errors.append)
        job.cancelled.connect(lambda: cancelled.append(True))
        job.ready.connect(lambda: ready.append(True))
        job.finished.connect(done.append)

        def start(info):
            asset = info.asset
            target = ReleaseTarget(asset.platform, asset.architecture, asset.minimum_os)
            monkeypatch.setattr(download, "current_release_target", lambda: target)
            job.download(info)

        try:
            yield SimpleNamespace(
                start=start,
                job=job,
                tmp_path=tmp_path,
                resource=resource,
                opened=opened,
                progress=progress,
                errors=errors,
                cancelled=cancelled,
                ready=ready,
                done=done,
            )
        finally:
            job.shutdown()
            dispose(job)


@pytest.mark.parametrize(
    ("platform", "action"),
    [
        ("windows", UpdateAction.REVEAL),
        ("macos", UpdateAction.OPEN),
        ("linux", UpdateAction.REVEAL),
    ],
)
def test_verified_assisted_handoff(transfer, platform, action):
    t = transfer
    info = offer(platform, action)
    t.start(info)
    t.start(info)
    assert wait_until(t.job.progress, lambda: 100 in t.progress)
    assert not t.opened and not t.ready and not t.done
    assert wait_until(t.job.prepared, lambda: t.job.has_package(info))
    t.job.install(info)
    assert wait_until(t.job.finished, lambda: bool(t.done))
    package = t.tmp_path / info.asset.filename
    assert package.read_bytes() == _DATA
    assert t.done == [str(package)]
    assert t.opened == [package if action == UpdateAction.OPEN else t.tmp_path]
    assert t.progress == sorted(set(t.progress))
    assert t.progress[-1] == 100
    assert not t.errors and not t.ready and len(t.resource.requests) == 1
    if os.name == "posix":
        assert os.access(package, os.X_OK) == (platform == "linux")


@pytest.mark.parametrize("body", [b"garbage", b"too long", b"short"])
def test_verification_failure_preserves_previous_package_and_allows_retry(transfer, body):
    t = transfer
    info = offer("linux", UpdateAction.REVEAL)
    package = t.tmp_path / info.asset.filename
    package.write_bytes(b"previous")
    t.resource.data = body
    t.start(info)
    assert wait_until(t.job.failed, lambda: bool(t.errors))
    assert not t.opened and not t.done and not t.ready and 100 not in t.progress
    assert package.read_bytes() == b"previous"
    assert list(t.tmp_path.iterdir()) == [package]
    t.resource.data = _DATA
    t.start(info)
    assert wait_until(t.job.prepared, lambda: t.job.has_package(info))
    t.job.install(info)
    assert wait_until(t.job.finished, lambda: bool(t.done))
    assert package.read_bytes() == _DATA


@pytest.mark.parametrize("mode", ["abort", "shutdown"])
def test_interrupt_stalled_read_without_waiting_for_more_bytes(transfer, mode):
    t = transfer
    t.resource.hold = Event()
    t.start(offer("linux", UpdateAction.REVEAL))
    assert wait_until(t.job.progress, lambda: bool(t.progress))
    if mode == "abort":
        t.job.abort()
        t.job.abort()
        assert wait_until(t.job.cancelled, lambda: bool(t.cancelled))
        assert len(t.cancelled) == 1
    else:
        t.job.shutdown()
        assert not t.cancelled
    assert not any(t.tmp_path.iterdir())
    assert not t.errors and not t.opened and not t.done and not t.ready


@pytest.mark.parametrize("change", ["path", "url", "action"])
def test_reject_invalid_offer_before_network_or_filesystem(transfer, change):
    t = transfer
    info = offer("linux", UpdateAction.REVEAL)
    if change == "path":
        asset = replace(info.asset, filename="../other.AppImage")
        info = replace(info, asset=asset, url=asset.download_url(info.version.tag))
    elif change == "url":
        info = replace(info, url="https://example.invalid/other")
    else:
        info = replace(info, action=UpdateAction.INSTALL)
    t.start(info)
    assert wait_until(t.job.failed, lambda: bool(t.errors))
    assert not t.resource.requests and not any(t.tmp_path.iterdir())


@pytest.mark.skipif(sys.platform != "win32", reason="Requires the Windows event protocol")
@pytest.mark.parametrize(("scope", "accept"), [("user", True), ("machine", False)])
def test_shell_decides_after_native_setup_ready(transfer, monkeypatch, scope, accept):
    if sys.platform != "win32":
        pytest.skip()
    import _winapi

    t = transfer
    launches = []
    handles = []
    installed = windows.Installation(t.tmp_path / "Solin", scope)
    monkeypatch.setattr(windows, "installation", lambda **kwargs: installed)

    def launch(args, **kwargs):
        if sys.platform != "win32":
            raise AssertionError
        launches.append(args)
        token = next(arg.split("=")[1] for arg in args if arg.startswith("/SOLINUPDATE="))
        handles.append(_winapi.OpenEventW(_winapi.SYNCHRONIZE, False, "Local\\SolinUpdateCancel-" + token))
        ready = _winapi.OpenEventW(2, False, "Local\\SolinUpdateReady-" + token)
        try:
            _winapi.SetEvent(ready)
        finally:
            _winapi.CloseHandle(ready)
        return SimpleNamespace(pid=os.getpid())

    monkeypatch.setattr(windows, "subprocess", SimpleNamespace(Popen=launch))
    info = offer("windows", UpdateAction.INSTALL)
    try:
        t.start(info)
        assert wait_until(t.job.prepared, lambda: t.job.has_package(info))
        assert not launches
        t.job.install(info)
        assert wait_until(t.job.ready, lambda: bool(t.ready)), t.errors
        assert not t.errors and not t.done and not t.opened
        assert _winapi.WaitForSingleObject(handles[0], 0) == _winapi.WAIT_TIMEOUT
        t.job.download(info)
        assert len(launches) == 1
        args = launches[0]
        assert ("/ALLUSERS" if scope == "machine" else "/CURRENTUSER") in args
        assert f"/DIR={installed.path}" in args and f"/SOLINPID={os.getpid()}" in args
        if accept:
            t.job.accept_shutdown()
        t.job.abort()
        t.job.shutdown()
        assert bool(t.cancelled) != accept
        assert (_winapi.WaitForSingleObject(handles[0], 0) == 0) != accept
    finally:
        for handle in handles:
            _winapi.CloseHandle(handle)


@pytest.mark.skipif(sys.platform != "win32", reason="Requires native Windows file access")
@pytest.mark.parametrize("reason", ["tampered", "timeout", "launch", "cancel"])
def test_windows_setup_failure_or_abort_keeps_application_open(transfer, monkeypatch, reason):
    t = transfer
    info = offer("windows", UpdateAction.INSTALL)
    installed = windows.Installation(t.tmp_path / "Solin", "user")
    launched = Event()

    def lookup(**kwargs):
        if reason == "tampered":
            package = next(t.tmp_path.glob("*.exe"))
            package.write_bytes(b"changed")
        return installed

    def launch(args, **kwargs):
        launched.set()
        if reason == "launch":
            raise PermissionError
        return SimpleNamespace(pid=os.getpid())

    monkeypatch.setattr(windows, "installation", lookup)
    monkeypatch.setattr(windows, "subprocess", SimpleNamespace(Popen=launch))
    monkeypatch.setattr(windows, "_READY_TIMEOUT_MS", 0 if reason == "timeout" else 5000)
    t.start(info)
    assert wait_until(t.job.prepared, lambda: t.job.has_package(info))
    assert not launched.is_set()
    t.job.install(info)
    if reason == "cancel":
        assert launched.wait(3)
        t.job.abort()
        assert wait_until(t.job.cancelled, lambda: bool(t.cancelled))
        assert not t.errors
    else:
        assert wait_until(t.job.failed, lambda: bool(t.errors))
        assert launched.is_set() == (reason != "tampered")
    assert not t.ready and not t.opened and not t.done


def test_cancel_after_download_suppresses_queued_handoff(transfer):
    t = transfer
    t.job.progress.connect(lambda percent: t.job.abort() if percent == 100 else None)
    t.start(offer("macos", UpdateAction.OPEN))
    assert wait_until(t.job.cancelled, lambda: bool(t.cancelled))
    assert not t.ready and not t.opened and not t.done and not t.errors


def test_package_replaced_before_open_is_not_handed_to_desktop(transfer):
    t = transfer
    info = offer("macos", UpdateAction.OPEN)

    t.start(info)
    assert wait_until(t.job.prepared, lambda: t.job.has_package(info))
    other = t.tmp_path / "other"
    other.write_bytes(b"changed")
    other.replace(t.tmp_path / info.asset.filename)
    t.job.install(info)
    assert wait_until(t.job.failed, lambda: bool(t.errors))
    assert not t.opened and not t.job.has_package(info)


def test_restore_validates_cache_and_ignores_changed_offers(transfer):
    t = transfer
    info = offer("linux", UpdateAction.REVEAL)
    t.start(info)
    assert wait_until(t.job.prepared, lambda: t.job.has_package(info))
    t.job.shutdown()
    fresh = installer.UpdateInstaller(directory=t.tmp_path)
    try:
        fresh.restore(info)
        assert wait_until(fresh.prepared, lambda: fresh.has_package(info))
        changed = replace(info, asset=replace(info.asset, sha256="f" * 64))
        fresh.install(changed)
        assert not fresh.has_package(changed)
        assert not t.opened
        fresh.install(info)
        assert wait_until(fresh.finished, lambda: bool(t.opened))
        assert len(t.resource.requests) == 1
    finally:
        fresh.shutdown()
        dispose(fresh)


def test_same_size_edit_with_original_timestamp_is_rejected(transfer):
    t = transfer
    info = offer("macos", UpdateAction.OPEN)
    t.start(info)
    assert wait_until(t.job.prepared, lambda: t.job.has_package(info))
    path = t.tmp_path / info.asset.filename
    stat = path.stat()
    path.write_bytes(b"x" * stat.st_size)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    t.job.install(info)
    assert wait_until(t.job.failed, lambda: bool(t.errors))
    assert not t.opened and not t.job.has_package(info)
