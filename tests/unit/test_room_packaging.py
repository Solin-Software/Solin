"""The room pair is independently replaceable inside the prepared runtime."""

import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import embed_hub_key, verify_room_package
from solin.core.releases import runtime
from tools.native import room


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cache = tmp_path / "cache"
    (cache / "licenses").mkdir(parents=True)
    (cache / room.GALENE).write_bytes(b"server")
    (cache / room.GALENE_LICENSE).write_bytes(b"notice")
    (cache / "other").write_bytes(b"unrelated")
    monkeypatch.setattr(room, "NATIVE", tmp_path)
    monkeypatch.setattr(room, "BUILD", tmp_path / "build")
    monkeypatch.setattr(room, "_build_bridge", lambda target: (target / room.BRIDGE).write_bytes(b"bridge"))
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args, 0))
    return cache


@pytest.mark.parametrize("packaged", [True, False])
def test_room_stages_only_helpers_and_notices(tmp_path: Path, server: Path, packaged: bool) -> None:
    root = tmp_path / "app" if packaged else room.BUILD
    runtime = root / "runtime"
    runtime.mkdir(parents=True)
    (runtime / "sidecar").write_bytes(b"existing")
    room.prepare(root if packaged else None, server)
    installed = runtime / "room"
    assert {p.name for p in installed.iterdir()} == {room.GALENE, room.BRIDGE, "licenses"}
    assert (installed / room.GALENE).read_bytes() == b"server"
    assert (installed / room.BRIDGE).read_bytes() == b"bridge"
    assert {p.read_bytes() for p in (installed / "licenses").iterdir()} == {
        b"notice",
        room.PROTOCOL_LICENSE.read_bytes(),
        (room.SOURCE / "THIRD_PARTY.md").read_bytes(),
    }
    assert (runtime / "sidecar").read_bytes() == b"existing"


@pytest.mark.parametrize("damage", ["bridge", "missing-server", "empty-license"])
def test_failure_preserves_both_helpers(server: Path, damage: str, monkeypatch: pytest.MonkeyPatch) -> None:
    room.prepare(None, server)
    (server / room.GALENE).write_bytes(b"replacement")

    def fail(stage: Path) -> None:
        raise RuntimeError("bridge failed")

    if damage == "bridge":
        monkeypatch.setattr(room, "_build_bridge", fail)
    elif damage == "missing-server":
        (server / room.GALENE).unlink()
    else:
        (server / room.GALENE_LICENSE).write_bytes(b"")
    with pytest.raises(RuntimeError):
        room.prepare(None, server)
    installed = room.BUILD / "runtime/room"
    assert (installed / room.GALENE).read_bytes() == b"server"
    assert (installed / room.BRIDGE).read_bytes() == b"bridge"


@pytest.mark.parametrize("damage", ["asset", "helper", "notice", "version", None])
def test_qualify_final_distribution(
    tmp_path: Path, server: Path, monkeypatch: pytest.MonkeyPatch, damage: str | None
) -> None:
    room.prepare(tmp_path, server)
    assets = tmp_path / verify_room_package.WEB
    shutil.copytree(room.PROTOCOL_LICENSE.parent, assets)
    installed = tmp_path / "runtime/room"
    bridge = installed / room.BRIDGE
    bridge.chmod(0o755)
    if damage == "asset":
        (assets / "app.js").write_bytes(b"stale")
    elif damage == "helper":
        bridge.unlink()
    elif damage == "notice":
        (installed / room.GALENE_LICENSE).write_bytes(b"")

    version = b"other" if damage == "version" else room.VERSION.encode()
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, stdout=version)
    )
    if damage is None:
        verify_room_package.verify(tmp_path)
    else:
        with pytest.raises(RuntimeError):
            verify_room_package.verify(tmp_path)


@pytest.fixture
def release_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "hub_access.py"
    shutil.copyfile(embed_hub_key.TARGET, target)
    monkeypatch.setattr(embed_hub_key, "TARGET", target)
    monkeypatch.setattr(sys, "argv", ["embed_hub_key.py"])
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    monkeypatch.setenv("SOLIN_BUILD_RUNNER", "github-hosted")
    monkeypatch.setenv("SOLIN_HUB_API_KEY", "shk_" + "x" * 43)
    return target


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("SOLIN_HUB_API_KEY", ""),
        ("SOLIN_HUB_API_KEY", "shk_" + "x" * 42),
        ("SOLIN_HUB_API_KEY", "shk_" + "x" * 43 + "\n"),
        ("GITHUB_ACTIONS", "false"),
        ("GITHUB_EVENT_NAME", "workflow_dispatch"),
        ("GITHUB_REF_TYPE", "branch"),
        ("SOLIN_BUILD_RUNNER", "self-hosted"),
    ],
)
def test_reject_invalid_key_or_non_release_checkout(
    release_source: Path, monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    original = release_source.read_bytes()
    monkeypatch.setenv(variable, value)
    with pytest.raises(SystemExit):
        embed_hub_key.main()
    assert release_source.read_bytes() == original


def test_preflight_is_read_only_and_only_release_binary_uses_key(
    release_source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = release_source.read_bytes()
    monkeypatch.setattr(runtime, "is_packaged", lambda: True)
    dev = runpy.run_path(str(release_source))
    assert not dev["has_api_key"](dev["DEFAULT_SERVER"])
    monkeypatch.setattr(sys, "argv", ["embed_hub_key.py", "--check"])
    embed_hub_key.main()
    assert release_source.read_bytes() == original
    monkeypatch.setattr(sys, "argv", ["embed_hub_key.py"])
    embed_hub_key.main()
    value = "shk_" + "x" * 43
    assert value not in release_source.read_text()
    monkeypatch.setenv("SOLIN_HUB_API_KEY", "ignored")
    packaged = runpy.run_path(str(release_source))
    assert packaged["api_key"](packaged["DEFAULT_SERVER"]) == value
    assert packaged["api_key"]("other.example.test") == ""
    with pytest.raises(SystemExit):
        embed_hub_key.prepare(value, release_source)
