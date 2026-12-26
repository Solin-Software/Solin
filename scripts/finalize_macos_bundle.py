"""Bind QML plugins to Nuitka's Qt libraries and sign the complete staged bundle."""

import argparse
import os
import re
import subprocess
from pathlib import Path

from tools.native.macos import native_files

_FRAMEWORK = re.compile(r"(?:^|/)(Qt\w+)\.framework/(?:Versions/[^/]+/)?\1$")


def _install_names(binary: Path) -> set[str]:
    output = subprocess.check_output(["otool", "-L", binary], text=True)
    # Universal binaries repeat the install names for each architecture.
    return {
        line.strip().split(" (compatibility version", 1)[0]
        for line in output.splitlines()
        if " (compatibility version" in line
    }


def verify_cryptography(directory: Path) -> None:
    """Do not let the Rust binding resolve Homebrew or CPython's private OpenSSL."""
    bindings = list((directory / "cryptography/hazmat/bindings").glob("_rust*.so"))
    if len(bindings) != 1:
        raise RuntimeError(f"Expected one packaged cryptography binding, found {bindings}")
    names = _install_names(bindings[0])
    if not names:
        raise RuntimeError(f"Cannot inspect Mach-O dependencies of {bindings[0]}")
    for name in names:
        if Path(name).name.startswith(("libssl.", "libcrypto.")):
            raise RuntimeError(f"Expected static OpenSSL in {bindings[0]}, found {name}")


def framework_links(binary: Path) -> dict[str, str]:
    """Map Mach-O Qt framework install names to flat bundle library names."""
    links = {}
    for path in _install_names(binary):
        if match := _FRAMEWORK.search(path):
            links[path] = match[1]
    return links


def normalize_qt(directory: Path) -> None:
    """Use one copy of Qt for Python, Quick Controls and Solin.Surface."""
    libraries = {p.name: p for p in directory.glob("Qt*") if p.is_file() and not p.suffix}
    if "QtCore" not in libraries:
        raise RuntimeError(f"Missing flat Qt runtime in {directory}")
    plugins = []
    for root in (directory / "PySide6/qml", directory / "runtime/qml"):
        binaries = [p for p in root.rglob("*") if p.suffix in {".dylib", ".so"} and p.is_file()]
        if not binaries:
            raise RuntimeError(f"No QML plugins found under {root}")
        plugins.extend(binaries)

    for binary in [*libraries.values(), *plugins]:
        changes = []
        for path, name in framework_links(binary).items():
            if name not in libraries:
                raise RuntimeError(f"Missing Qt dependency: {binary} -> {path}")
            target = f"@executable_path/{name}"
            if binary == libraries[name]:
                changes.extend(["-id", target])
            else:
                changes.extend(["-change", path, target])
        if changes:
            binary.chmod(binary.stat().st_mode | 0o200)
            subprocess.run(["install_name_tool", *changes, binary], check=True)
            if unresolved := framework_links(binary):
                raise RuntimeError(f"Unresolved Qt dependencies in {binary}: {unresolved}")


def place_resources(directory: Path, binaries: list[Path]) -> None:
    """Keep data out of the code directory and preserve relative runtime lookups."""
    resources = directory.parent / "Resources"
    code = {path for binary in binaries for path in (binary, *binary.parents)}
    pending = [directory]
    while pending:
        for path in pending.pop().iterdir():
            if path.is_symlink():
                continue
            if path in code:
                # Nested bundles own their internal resource layouts and signatures.
                if path.is_dir() and path.suffix not in {".framework", ".plugin", ".app"}:
                    pending.append(path)
                continue
            target = resources / path.relative_to(directory)
            if target.exists() or target.is_symlink():
                raise RuntimeError(f"Conflicting bundle resource: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            path.rename(target)
            path.symlink_to(os.path.relpath(target, path.parent), target_is_directory=target.is_dir())


def finalize(bundle: Path, architecture: str) -> None:
    bundle = bundle.resolve(strict=True)
    directory = bundle / "Contents/MacOS"
    verify_cryptography(directory)
    normalize_qt(directory)
    binaries = native_files(bundle)
    if directory / "main" not in binaries:
        raise RuntimeError("Missing Mach-O application executable")
    place_resources(directory, binaries)

    # Sign from the inside out. The private runtime includes executables and
    # libraries outside the standard locations inspected by codesign.
    nested = set()
    for binary in binaries:
        if not binary.is_relative_to(bundle):
            raise RuntimeError(f"External binary in application bundle: {binary}")
        subprocess.run(["lipo", binary, "-verify_arch", architecture], check=True)
        if binary != directory / "main":
            nested.add(binary)
        for parent in binary.parents:
            if parent == bundle:
                break
            if parent.suffix in {".framework", ".plugin", ".app"}:
                nested.add(parent)
    for target in sorted(nested, key=lambda path: len(path.parts), reverse=True):
        subprocess.run(["codesign", "--force", "--sign", "-", target], check=True)
    subprocess.run(["codesign", "--force", "--sign", "-", bundle], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", "--verbose=2", bundle], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--architecture", choices=("arm64", "x86_64"), required=True)
    args = parser.parse_args()
    finalize(args.bundle, args.architecture)
