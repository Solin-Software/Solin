"""ONVIF editor lifetime with real session tasks and no network I/O."""

import logging
from threading import Event, get_ident

import pytest
from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication

from solin.core.cameras import onvif_discovery
from solin.core.cameras.ptz.engine import PtzCancellation
from solin.core.tasks import Tasks
from solin.features.scenes.onvif import OnvifDiscovery
from tests.support.qt import dispose
from tests.support.signals import wait_for_signal

_DEVICE = {"name": "Room", "endpoint": "http://192.168.1.10/device"}
_STREAM = {"name": "HD", "uri": "rtsp://192.168.1.10/live", "endpoint": "", "profileToken": "hd"}


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch):
    app = QGuiApplication.instance() or QGuiApplication([])
    owner = QObject(app)
    tasks = Tasks(owner)
    monkeypatch.setattr(onvif_discovery, "search", lambda *_: [_DEVICE.copy()])
    monkeypatch.setattr(onvif_discovery, "streams", lambda *_: [_STREAM.copy()])
    discovery = OnvifDiscovery(owner, tasks)
    try:
        yield discovery, tasks
    finally:
        discovery.close()
        tasks.shutdown()
        dispose(owner)


def test_request_state_is_published_on_gui_thread_and_reset_clears_selection(session, monkeypatch):
    discovery, tasks = session
    workers = []
    observers = []

    def connect(endpoint, username, password, cancel):
        workers.append((get_ident(), endpoint, username, password))
        return [_STREAM.copy()]

    monkeypatch.setattr(onvif_discovery, "streams", connect)
    discovery.changed.connect(lambda: observers.append(get_ident()))
    assert not tasks.running and not discovery.busy
    discovery.search("")
    assert discovery.busy
    wait_for_signal(tasks.idle)
    assert not discovery.busy and discovery.devices == [_DEVICE]
    discovery.connectDevice(_DEVICE["endpoint"], "operator", "private")
    assert discovery.busy and not discovery.streams
    wait_for_signal(tasks.idle)
    assert discovery.devices == [_DEVICE] and discovery.streams == [_STREAM]
    assert not discovery.error and not discovery.busy
    assert workers[0][0] != get_ident()
    assert workers[0][1:] == (_DEVICE["endpoint"], "operator", "private")
    assert set(observers) == {get_ident()}
    discovery.reset()
    assert not discovery.devices and not discovery.streams


@pytest.mark.parametrize("action", ["replace", "reset", "close"])
def test_retired_request_cannot_publish_or_cancel_unrelated_work(session, monkeypatch, action):
    discovery, tasks = session
    started, release, unrelated = Event(), Event(), Event()
    tokens: list[PtzCancellation] = []

    def old(*args):
        tokens.append(args[-1])
        started.set()
        release.wait(5)
        return [_STREAM.copy()]

    monkeypatch.setattr(onvif_discovery, "streams", old)
    tasks.start(lambda _: release.wait(5), lambda _: unrelated.set())
    discovery.connectDevice(_DEVICE["endpoint"], "", "")
    try:
        assert started.wait(5)
        if action == "replace":
            discovery.search("")
            wait_for_signal(discovery.changed)
            assert discovery.devices == [_DEVICE]
        elif action == "reset":
            discovery.reset()
        else:
            discovery.close()
            discovery.search("")
        assert tokens[0].cancelled and not discovery.busy and tasks.running
    finally:
        release.set()
    wait_for_signal(tasks.idle)
    assert unrelated.is_set()
    assert not discovery.streams and not discovery.error
    assert discovery.devices == ([_DEVICE] if action == "replace" else [])


def test_errors_are_redacted_and_retry_keeps_device_list(session, monkeypatch, caplog):
    discovery, tasks = session
    discovery.search("")
    wait_for_signal(tasks.idle)
    failures = iter([RuntimeError("private"), onvif_discovery.DiscoveryError("onvif_authentication_failed")])

    def fail(*args):
        raise next(failures)

    monkeypatch.setattr(onvif_discovery, "streams", fail)
    with caplog.at_level(logging.WARNING):
        for code in ("onvif_query_failed", "onvif_authentication_failed"):
            discovery.connectDevice(_DEVICE["endpoint"], "operator", "private")
            assert discovery.busy and not discovery.error
            wait_for_signal(tasks.idle)
            assert discovery.error == code and not discovery.streams
            assert discovery.devices == [_DEVICE]
    assert "private" not in caplog.text


def test_reset_from_start_notification_discards_already_queued_completion(session):
    discovery, tasks = session

    def reset_when_started():
        if discovery.busy:
            discovery.reset()

    discovery.changed.connect(reset_when_started)
    discovery.search("")
    wait_for_signal(tasks.idle)
    assert not discovery.busy and not discovery.devices and not discovery.error
