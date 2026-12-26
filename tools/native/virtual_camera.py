"""Build the portable camera contract and the isolated Windows DirectShow harness."""

import hashlib
import json
import tarfile
import tempfile
from pathlib import Path

from scripts import _windows_pe

from . import inputs
from .common import CACHE, NATIVE, ROOT, _publish_runtime, build_lock, compile_project

SOURCE = ROOT / "native/virtual_camera"
MACHINES = {"x64": 0x8664, "x86": 0x014C}
LICENSES = ("directshow-baseclasses.LICENSE", "libyuv.LICENSE")
SYSTEM_IMPORTS = {
    "advapi32.dll",
    "bcrypt.dll",
    "gdi32.dll",
    "kernel32.dll",
    "ole32.dll",
    "oleaut32.dll",
    "user32.dll",
}


def _sources(repository: str, revision: str, digest: str, *folders: str) -> Path:
    archive = inputs.download(
        CACHE / "virtual-camera" / f"{revision}.tar.gz",
        f"https://github.com/{repository}/archive/{revision}.tar.gz",
        digest,
    )
    # Keep the large Windows samples tree and its long paths out of both build trees.
    name = repository.split("/")[-1]
    destination = NATIVE / name
    prefix = f"{name}-{revision}/"
    paths = tuple(prefix + folder for folder in folders)
    with tempfile.TemporaryDirectory(dir=NATIVE) as staging, tarfile.open(archive) as bundle:
        for member in bundle:
            if member.isfile() and member.name.startswith(paths):
                bundle.extract(member, staging, filter="data")
        _publish_runtime(Path(staging) / prefix, destination)
    return destination


def _windows_options() -> list[str]:
    baseclasses = "Samples/Win7Samples/multimedia/directshow/baseclasses/"
    samples = _sources(
        "microsoft/Windows-classic-samples",
        "d59e5f1dc9c768615e4e1ab1f0f009e6a3ed747c",
        "21ab0b0cfdad99f83a0b1bf866441eab3d5d2bf8159f6a516d6ea8c7655ad65b",
        baseclasses,
    )
    libyuv = _sources(
        "lemenkov/libyuv",
        "eb6e7bb63738e29efd82ea3cf2a115238a89fa51",
        "0442ca69a608985bd8c220d9decfa9eba8331a2791957fcd2bec94a654b10562",
        "include/",
        "source/",
    )
    return [f"-DSOLIN_BASECLASSES:PATH={samples / baseclasses}", f"-DSOLIN_LIBYUV:PATH={libyuv}"]


def build(stage: Path, system: str, host: str, *, benchmark: bool) -> None:
    options = ["-DSOLIN_VIRTUAL_CAMERA_BUILD_TESTS=ON"]
    if system != "windows":
        compile_project(SOURCE, NATIVE / "virtual-camera-transport", system, host, options, None)
        return
    options.extend(_windows_options())
    options.append(f"-DSOLIN_VIRTUAL_CAMERA_BENCHMARK={'ON' if benchmark else 'OFF'}")
    for arch in MACHINES:
        compile_project(
            SOURCE,
            NATIVE / f"virtual-camera-{arch}",
            system,
            host if arch == "x64" else arch,
            options,
            stage,
        )


def _manifest(root: Path) -> dict[str, object]:
    filters = {}
    for arch, expected in MACHINES.items():
        path = root / arch / "solin-virtual-camera.dll"
        if _windows_pe.pe_machine(path) != expected:
            raise RuntimeError(f"Missing or invalid {arch} filter: {path}")
        imports = {name.casefold() for name in _windows_pe.pe_imports(path)}
        if not imports or imports - SYSTEM_IMPORTS:
            raise RuntimeError(f"Invalid {arch} filter imports: {sorted(imports - SYSTEM_IMPORTS)}")
        filters[arch] = {
            "path": path.relative_to(root).as_posix(),
            "machine": expected,
            "imports": sorted(imports),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    licenses = {}
    for name in LICENSES:
        path = root / "share/licenses/solin-virtual-camera" / name
        contents = path.read_bytes()
        if not contents or contents != (SOURCE / "third_party" / name).read_bytes():
            raise RuntimeError(f"Invalid notice: {path}")
        licenses[path.relative_to(root).as_posix()] = hashlib.sha256(contents).hexdigest()
    return {"schema_version": 1, "filters": filters, "licenses": licenses}


def verify(root: Path) -> None:
    manifest = root / "runtime-manifest.json"
    if json.loads(manifest.read_text(encoding="utf-8")) != _manifest(root):
        raise RuntimeError("Virtual-camera payload does not match its manifest")
    expected = {
        manifest,
        *(root / arch / "solin-virtual-camera.dll" for arch in MACHINES),
        *(root / "share/licenses/solin-virtual-camera" / name for name in LICENSES),
    }
    if {path for path in root.rglob("*") if path.is_file()} != expected:
        raise RuntimeError("Unexpected files in virtual-camera payload")


def prepare(application_dir: Path | None, *, benchmark: bool) -> None:
    system, host = inputs.target()
    if application_dir is not None:
        if system != "windows":
            raise RuntimeError("DirectShow packaging requires Windows")
        if not (application_dir / "Solin.exe").is_file():
            raise RuntimeError(f"Incomplete Solin application directory: {application_dir}")
    parent = application_dir.resolve() / "native" if application_dir else NATIVE
    destination = parent / "virtual-camera"
    if any(path.is_symlink() or path.is_junction() for path in (parent, destination)):
        raise RuntimeError(f"Refusing a redirected filter destination: {destination}")
    parent.mkdir(parents=True, exist_ok=True)
    with build_lock(NATIVE / "virtual-camera.lock"), tempfile.TemporaryDirectory(dir=parent) as staging:
        stage = Path(staging)
        build(stage, system, host, benchmark=benchmark)
        if system == "windows":
            payload = stage / "virtual-camera"
            (payload / "runtime-manifest.json").write_text(
                json.dumps(_manifest(payload), indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            verify(payload)
            _publish_runtime(payload, destination)
            print(f"Qualified DirectShow filters ready at {destination}")
