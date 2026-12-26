"""Real HTTP requests against the receive listener on loopback."""

import re
import socket
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from os import urandom
from queue import Queue
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from solin.features.receive import server
from solin.features.receive.page import render
from solin.features.receive.server import Progress, UploadServer
from solin.features.receive.uploads import FREE_SPACE_RESERVE, MAX_FILES
from tests.support.receive import Device

HOST = "127.0.0.1"


class Session:
    def __init__(self, folder):
        self.folder = folder
        self.files: Queue = Queue()
        self.progress: Queue[Progress] = Queue()
        self.server = UploadServer(
            folder,
            lambda: "<p>page</p>",
            received=self.files.put,
            progress=self.progress.put,
            ports=range(18766, 18866),
        )
        self.server.start(HOST)
        self.device = Device(self.server.url)

    def until(self, ready) -> Progress:
        while not ready(value := self.progress.get(timeout=5)):
            pass
        return value

    def stages(self):
        return list(self.folder.glob("*"))


@pytest.fixture
def session(tmp_path):
    value = Session(tmp_path / "playlist_media")
    yield value
    value.server.stop()


def test_file_is_streamed_to_its_own_folder_with_progress(session):
    data = urandom(5 * 1024 * 1024 + 7)
    assert session.device.send("Vídeo.MP4", data) == 201
    file = session.files.get(timeout=5)
    assert file.path.name == "Vídeo.mp4"
    assert file.path.parent == file.stage
    assert file.path.read_bytes() == data
    last = session.until(lambda value: value.received == len(data))
    assert (last.name, last.files, last.total) == ("Vídeo.mp4", 1, len(data))
    assert session.until(lambda value: not value.files) == Progress()


def test_devices_send_files_with_the_same_name_at_the_same_time(session):
    contents = [urandom(600_000) for _ in range(5)]
    with ThreadPoolExecutor() as pool:
        assert set(pool.map(lambda data: session.device.send("IMG_0001.jpg", data), contents)) == {201}
    files = [session.files.get(timeout=5) for _ in contents]
    assert sorted(file.path.read_bytes() for file in files) == sorted(contents)


def test_interrupted_upload_leaves_no_file_and_can_be_sent_again(session):
    connection = session.device.begin("a.mp4", 1000, b"x" * 400)
    session.until(lambda value: value.files == 1)
    connection.close()
    session.until(lambda value: not value.files)
    assert not session.stages()
    assert session.device.send("a.mp4", b"x" * 1000) == 201
    assert session.files.get(timeout=5).path.stat().st_size == 1000


def test_stalled_upload_is_dropped(session):
    with patch.object(server, "_STALL_SECONDS", 0.05):
        connection = session.device.begin("a.mp4", 1000, b"x")
        session.until(lambda value: value.files == 1)
        session.until(lambda value: not value.files)
        connection.close()
    assert not session.stages()


def test_stop_cancels_an_active_upload_and_closes_the_link(session):
    connection = session.device.begin("a.mp4", 10_000_000, b"x" * 1000)
    session.until(lambda value: value.files == 1)
    session.server.stop()
    connection.close()
    assert not session.stages()
    assert session.files.empty()
    # Another process may take the released port, but the page must be gone.
    with suppress(OSError):
        assert session.device.request("GET")[0] != 200


def test_page_is_private_and_confined(session):
    device = session.device
    status, body, response = device.request("GET")
    assert (status, body) == (200, b"<p>page</p>")
    policy = response.headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy
    assert "unsafe" not in policy
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert device.request("GET", "index.html")[0] == 404
    assert device.request("GET", "status")[0] == 204


def test_everything_the_page_loads_is_served(session):
    links = re.findall(r'(?:href|src)="([^"#]+)"', render("en", "dark"))
    assert links
    for link in links:
        assert session.device.request("GET", link)[0] == 200


@pytest.mark.parametrize("path", ["", "uploads", "status", "app.js"])
def test_another_token_finds_nothing(session, path):
    session.device.root = "/" + "x" * 16 + "/"
    assert session.device.request("POST" if path == "uploads" else "GET", path, b"{}")[0] == 404


@pytest.mark.parametrize(
    "headers", [{"Host": "solin.example"}, {"Origin": "http://evil.example"}, {"Origin": ""}]
)
def test_other_hosts_and_origins_cannot_send(session, headers):
    body = b'{"name": "a.png", "size": 1}'
    assert session.device.request("POST", "uploads", body, **headers)[0] == 403


@pytest.mark.parametrize(
    "body", [b"", b"[]", b"{}", b'{"name": 1, "size": 1}', b'{"name": "a.png", "size": true}']
)
def test_malformed_offers_are_rejected(session, body):
    assert session.device.request("POST", "uploads", body)[0] == 400


def test_upload_must_match_its_offer_and_be_used_once(session):
    key = session.device.offer("a.png", 4)["id"]
    assert session.device.request("PUT", f"uploads/{key}", b"12345")[0] == 400
    assert session.device.request("PUT", f"uploads/{key}", b"1234")[0] == 201
    assert session.device.request("PUT", f"uploads/{key}", b"1234")[0] == 404
    assert session.device.request("PUT", "uploads/unknown", b"1234")[0] == 404


def test_offers_are_refused_before_the_body(session):
    device = session.device
    assert device.offer("a.exe", 10) == {"error": "type"}
    free = SimpleNamespace(free=FREE_SPACE_RESERVE + 100)
    with patch.object(server.shutil, "disk_usage", return_value=free):
        assert "id" in device.offer("a.png", 60)
        # The first reservation counts even before its body arrives.
        assert device.offer("b.png", 60) == {"error": "space"}
    session.server._accepted = MAX_FILES
    assert device.offer("a.png", 1) == {"error": "limit"}


def test_abandoned_reservations_expire(session):
    for _ in range(server._MAX_ACTIVE):
        assert "id" in session.device.offer("a.png", 1)
    assert session.device.offer("a.png", 1) == {"error": "busy"}
    with patch.object(server, "_RESERVATION_SECONDS", 0):
        assert "id" in session.device.offer("a.png", 1)


def test_disk_failure_is_reported_and_cleaned(session):
    with patch.object(server.UploadServer, "_write", side_effect=OSError("disk")):
        assert session.device.send("a.png", b"1") == 500
    assert not session.stages()
    assert session.files.empty()


def test_occupied_port_moves_to_the_next(tmp_path):
    with socket.create_server((HOST, 0)) as occupied:
        port = occupied.getsockname()[1]
        value = UploadServer(tmp_path, str, received=print, progress=print, ports=range(port, port + 1))
        with pytest.raises(RuntimeError):
            value.start(HOST)
        assert not value.is_running
        value = UploadServer(tmp_path, str, received=print, progress=print, ports=range(port, port + 20))
        value.start(HOST)
        assert f":{port}/" not in value.url
        value.stop()
