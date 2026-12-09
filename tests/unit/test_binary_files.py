from __future__ import annotations

import os
import ctypes
import errno
from pathlib import Path
from types import SimpleNamespace

import pytest

from solin.core.storage import binary_files


@pytest.mark.skipif(os.name == "nt", reason="Windows publishes with an exclusive rename")
def test_move_file_exclusive_keeps_publication_when_hard_link_cleanup_fails(tmp_path, monkeypatch):
    source = tmp_path / "staged.mp4"
    destination = tmp_path / "recording.mp4"
    source.write_bytes(b"complete recording")
    original_unlink = Path.unlink

    def unsupported_rename(*args):
        ctypes.set_errno(errno.ENOTSUP)
        return -1

    def fail_source_cleanup(path, *args, **kwargs):
        if path == source:
            raise PermissionError("cannot remove staging link")
        original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(
        ctypes, "CDLL", lambda *args, **kwargs: SimpleNamespace(renameat2=unsupported_rename, renamex_np=unsupported_rename),
    )
    monkeypatch.setattr(Path, "unlink", fail_source_cleanup)

    assert not binary_files.move_file_exclusive(source, destination)
    assert destination.samefile(source)
    assert destination.read_bytes() == b"complete recording"


def test_write_bytes_atomic_replaces_content_without_leaving_temporary_files(tmp_path) -> None:
    target = tmp_path / "exports" / "certificate.cer"

    binary_files.write_bytes_atomic(target, b"first", mode=0o644)
    binary_files.write_bytes_atomic(target, b"second", mode=0o644)

    assert target.read_bytes() == b"second"
    assert list(target.parent.glob(".certificate.cer.*")) == []


def test_write_bytes_atomic_removes_temporary_file_when_replacement_fails(
    tmp_path,
    monkeypatch,
) -> None:
    target = tmp_path / "certificate.cer"

    def fail_replace(_source, _target) -> None:
        raise OSError("disk unavailable")

    monkeypatch.setattr(binary_files.os, "replace", fail_replace)

    with pytest.raises(OSError, match="disk unavailable"):
        binary_files.write_bytes_atomic(target, b"certificate")

    assert not target.exists()
    assert list(tmp_path.glob(".certificate.cer.*")) == []


def test_publish_bytes_immutable_never_replaces_a_different_writer(tmp_path) -> None:
    target = tmp_path / "operations" / "immutable.json"

    assert binary_files.publish_bytes_immutable(target, b"first")
    assert not binary_files.publish_bytes_immutable(target, b"first")
    with pytest.raises(FileExistsError):
        binary_files.publish_bytes_immutable(target, b"second")

    assert target.read_bytes() == b"first"
    assert list(target.parent.glob(".immutable.json.*")) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits are not enforced on Windows")
def test_write_bytes_atomic_applies_requested_posix_mode(tmp_path) -> None:
    target = tmp_path / "private.key"

    binary_files.write_bytes_atomic(target, b"secret", mode=0o600)

    assert target.stat().st_mode & 0o777 == 0o600
