# pyright: strict
"""Physical media deletion across independent workers."""

import errno
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

import pytest

from solin.core.media.deletion import (
    FileIdentity,
    MediaDeletionError,
    MediaInUseError,
    MediaLease,
    delete_file,
    deletion_guard,
)
from solin.core.media.sidecar.player import Player


def test_late_play_cannot_reopen_a_released_local_source(tmp_path: Path) -> None:
    path = tmp_path / "clip.wav"
    path.touch()
    releases: list[int] = []
    player = Player(Mock(), on_release=releases.append)
    with patch("solin.core.media.sidecar.player.Source") as decoder:
        try:
            player.command(dict(type="open", epoch=1, path=str(path), volume=0, rate=1, leased=True))
            player.command(dict(type="stop"))
            assert releases == [1]
            player.command(dict(type="play"))
            decoder.assert_called_once()
        finally:
            player.shutdown()


def test_multiple_consumers_protect_the_file_and_its_ancestors(tmp_path: Path) -> None:
    folder = tmp_path / "slides"
    folder.mkdir()
    slide = folder / "one.png"
    slide.write_bytes(b"slide")
    first, second = MediaLease(), MediaLease()
    try:
        first.pin(slide)
        second.pin(folder / ".." / "slides" / slide.name)
        with pytest.raises(MediaInUseError) as failure:
            delete_file(slide)
        assert failure.value.reason == "in_use"
        first.release()
        with pytest.raises(MediaInUseError), deletion_guard(folder):
            pytest.fail("Reserved an active folder")
        assert slide.read_bytes() == b"slide"
    finally:
        first.release()
        second.release()
    delete_file(slide)
    assert not slide.exists()


def test_archive_reservation_excludes_new_users_and_overlapping_removals(tmp_path: Path) -> None:
    folder = tmp_path / "album"
    folder.mkdir()
    source = folder / "track.wav"
    source.touch()
    started, finish = Event(), Event()

    def archive() -> None:
        with deletion_guard(folder):
            started.set()
            assert finish.wait(5)
            raise PermissionError(errno.EACCES, "Denied")

    lease = MediaLease()
    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(archive)
        try:
            assert started.wait(5)
            with pytest.raises(MediaInUseError) as failure:
                lease.pin(source)
            assert failure.value.reason == "busy"
            for target in (source, folder, tmp_path):
                with pytest.raises(MediaInUseError), deletion_guard(target):
                    pytest.fail("Overlapping deletion")
            lease.pin(tmp_path / "album-copy" / source.name)
        finally:
            lease.release()
            finish.set()
        with pytest.raises(MediaDeletionError) as error:
            pending.result(timeout=5)
        assert error.value.reason == "permission_denied"
        assert isinstance(error.value.__cause__, PermissionError)
    delete_file(source)


def test_confirmed_target_cannot_be_replaced_or_redirected(tmp_path: Path) -> None:
    file = tmp_path / "media"
    file.write_bytes(b"A")
    selection = FileIdentity.capture(file)
    file.rename(tmp_path / "old")
    file.write_bytes(b"B")
    with pytest.raises(MediaDeletionError) as changed:
        delete_file(file, expected=selection)
    assert changed.value.reason == "changed"
    assert file.read_bytes() == b"B"
    with pytest.raises(MediaDeletionError) as protected:
        delete_file(tmp_path)
    assert protected.value.reason == "protected"
    with pytest.raises(MediaDeletionError) as missing:
        delete_file(tmp_path / "absent")
    assert missing.value.reason == "missing"


def test_hardlink_cannot_bypass_a_file_lease_or_reservation(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.touch()
    alias = tmp_path / "other"
    alias.hardlink_to(source)
    lease = MediaLease()
    try:
        lease.pin(alias)
        with pytest.raises(MediaInUseError):
            delete_file(source)
        lease.release()
        with deletion_guard(source), pytest.raises(MediaInUseError):
            lease.pin(alias)
    finally:
        lease.release()


def test_policy_and_identity_are_checked_inside_the_reservation(tmp_path: Path) -> None:
    source = tmp_path / "track.wav"
    source.write_bytes(b"original")
    selection = FileIdentity.capture(source)

    def authorize() -> bool:
        with pytest.raises(MediaInUseError):
            delete_file(source)
        source.write_bytes(b"replacement")
        return True

    with pytest.raises(MediaDeletionError) as changed:
        delete_file(source, expected=selection, authorize=authorize)
    assert changed.value.reason == "changed"
    with pytest.raises(MediaDeletionError) as denied:
        delete_file(source, authorize=lambda: False)
    assert denied.value.reason == "protected"
    assert source.read_bytes() == b"replacement"


def test_external_busy_error_is_not_attributed_to_playback(tmp_path: Path) -> None:
    with pytest.raises(MediaDeletionError) as error, deletion_guard(tmp_path):
        raise OSError(errno.EBUSY, "External lock")
    assert error.value.reason == "io"
    assert not isinstance(error.value, MediaInUseError)


def test_directory_aliases_protect_both_the_original_and_the_access_path(tmp_path: Path) -> None:
    folder = tmp_path / "root"
    folder.mkdir()
    (folder / "clip").touch()
    alias = tmp_path / "alias"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(folder), str(alias))
    else:
        alias.symlink_to(folder, target_is_directory=True)
    lease = MediaLease()
    try:
        lease.pin(alias / "clip")
        for path in (folder, alias):
            with pytest.raises(MediaInUseError), deletion_guard(path):
                pytest.fail("An alias bypassed folder protection")
        lease.release()
        with deletion_guard(folder), pytest.raises(MediaInUseError):
            lease.pin(alias / "clip")
    finally:
        lease.release()
