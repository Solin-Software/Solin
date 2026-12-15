"""Repair wheel-expanded framework aliases and bind Mach-O loaders to the private framework tree."""

import filecmp
import os
import plistlib
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from xml.parsers.expat import ExpatError

from .extract import _require_file

_MACOS_LIBOBS_EFFECTS = (
    "default",
    "default_rect",
    "opaque",
    "solid",
    "repeat",
    "format_conversion",
    "bicubic_scale",
    "lanczos_scale",
    "area",
    "bilinear_lowres_scale",
    "premultiplied_alpha",
)


def _validate_macos_links(root: Path) -> None:
    """Only preserve relative, live links contained in this relocatable runtime."""
    resolved_root = root.resolve()
    for path in root.rglob("*"):
        if not path.is_symlink():
            continue
        try:
            target = path.resolve(strict=True)
        except OSError as exc:
            raise RuntimeError(f"Invalid libobs runtime link: {path}") from exc
        if not target.is_relative_to(resolved_root):
            raise RuntimeError(f"libobs runtime link escapes its bundle: {path}")
        if path.readlink().is_absolute():
            raise RuntimeError(f"libobs runtime link must be relative: {path}")
        if target.is_dir() and path.parent.resolve().is_relative_to(target):
            raise RuntimeError(f"Cyclic libobs runtime directory link: {path}")


def _framework_alias_matches(alias: Path, canonical: Path) -> bool:
    """Accept intact links or identical copies produced by wheel installation."""
    if alias.is_symlink():
        return alias.resolve() == canonical.resolve()
    if alias.is_dir() and canonical.is_dir():
        names = {path.name for path in canonical.iterdir()}
        return names == {path.name for path in alias.iterdir()} and all(
            _framework_alias_matches(alias / name, canonical / name) for name in names
        )
    return (
        alias.is_file()
        and canonical.is_file()
        and filecmp.cmp(
            alias,
            canonical,
            shallow=False,
        )
    )


def _macos_framework_aliases(root: Path) -> list[tuple[Path, Path, str]]:
    """Validate the pinned single-version frameworks and describe their aliases."""
    aliases: list[tuple[Path, Path, str]] = []
    for framework in sorted((root / "Frameworks").glob("*.framework")):
        versions = framework / "Versions"
        candidates = (
            [path for path in versions.iterdir() if path.name != "Current"] if versions.is_dir() else []
        )
        if len(candidates) != 1 or not candidates[0].is_dir() or candidates[0].is_symlink():
            raise RuntimeError(f"Expected one canonical framework version: {framework}")
        version = candidates[0]
        metadata_path = version / "Resources" / "Info.plist"
        _require_file(metadata_path)
        try:
            with metadata_path.open("rb") as stream:
                metadata = plistlib.load(stream)
        except (plistlib.InvalidFileException, ValueError, ExpatError) as exc:
            raise RuntimeError(f"Invalid framework metadata: {metadata_path}") from exc
        if not isinstance(metadata, dict):
            raise RuntimeError(f"Invalid framework metadata: {metadata_path}")
        executable = metadata.get("CFBundleExecutable")
        identifier = metadata.get("CFBundleIdentifier")
        if (
            not isinstance(executable, str)
            or not executable
            or executable in {".", ".."}
            or "/" in executable
            or "\\" in executable
            or not isinstance(identifier, str)
            or not identifier
            or metadata.get("CFBundlePackageType") != "FMWK"
        ):
            raise RuntimeError(f"Invalid framework metadata: {metadata_path}")
        _require_file(version / executable)
        if framework.name == "libobs.framework":
            if version.name != "A" or executable != "libobs" or identifier != "com.obsproject.libobs":
                raise RuntimeError(f"Unexpected pinned libobs framework metadata: {metadata_path}")
            for effect in _MACOS_LIBOBS_EFFECTS:
                _require_file(version / "Resources" / f"{effect}.effect")
        framework_aliases = [(versions / "Current", version, version.name)]
        framework_aliases.extend(
            (framework / name, version / name, f"Versions/Current/{name}")
            for name in (executable, "Resources", "Headers", "Modules")
            if (version / name).exists()
        )
        for alias, canonical, relative in framework_aliases:
            if (alias.exists() or alias.is_symlink()) and not _framework_alias_matches(alias, canonical):
                raise RuntimeError(f"Conflicting framework alias: {alias}")
            aliases.append((alias, canonical, relative))
    return aliases


def normalize_frameworks(root: Path) -> None:
    """Rebuild wheel-expanded aliases in staging without changing the installation."""
    _validate_macos_links(root)
    for alias, canonical, relative in _macos_framework_aliases(root):
        if alias.is_symlink():
            continue
        if alias.is_dir():
            shutil.rmtree(alias)
        else:
            alias.unlink(missing_ok=True)
        alias.symlink_to(relative, target_is_directory=canonical.is_dir())


def _native_files(root: Path) -> list[Path]:
    result: list[Path] = []
    visited: set[Path] = set()
    for path in sorted(root.rglob("*")):
        if path.is_file():
            path = path.resolve()
            if path in visited:
                continue
            visited.add(path)
            with path.open("rb") as stream:
                magic = stream.read(4)
            if magic in (
                b"\x7fELF",
                b"\xcf\xfa\xed\xfe",
                b"\xfe\xed\xfa\xcf",
                b"\xce\xfa\xed\xfe",
                b"\xfe\xed\xfa\xce",
                b"\xca\xfe\xba\xbe",
                b"\xbe\xba\xfe\xca",
                b"\xca\xfe\xba\xbf",
                b"\xbf\xba\xfe\xca",
            ):
                result.append(path)
    return result


def relocate(root: Path, *, binaries: Sequence[Path] | None = None) -> None:
    """Resolve OBS's framework paths relative to each staged Mach-O loader."""
    root_resolved = root.resolve()
    frameworks = (root / "Frameworks").resolve()
    if binaries is None:
        inventory = targets = _native_files(root)
    else:
        inventory = None
        targets = list(dict.fromkeys(path.resolve() for path in binaries))
    for binary in targets:
        output = subprocess.run(
            ["otool", "-L", str(binary)],
            check=True,
            capture_output=True,
        ).stdout.decode("utf-8")
        for line in output.splitlines()[1:]:
            dependency = line.strip().split(" (", 1)[0]
            if dependency.startswith(("/System/Library/", "/usr/lib/")):
                continue
            preserve_dependency = False
            if dependency.startswith("@loader_path/"):
                target = (binary.parent / dependency.removeprefix("@loader_path/")).resolve()
                preserve_dependency = target.is_file()
            elif dependency.startswith("@rpath/"):
                target = root / "Frameworks" / dependency.removeprefix("@rpath/")
                preserve_dependency = target.is_file()
            elif "/Frameworks/" in dependency:
                target = root / "Frameworks" / dependency.split("/Frameworks/", 1)[1]
            else:
                target = root / "Frameworks" / Path(dependency).name
            if not target.is_file():
                if inventory is None:
                    inventory = _native_files(root)
                candidates = [p for p in inventory if p.name == Path(dependency).name]
                if len(candidates) != 1:
                    raise RuntimeError(f"Unresolved libobs dependency: {binary} -> {dependency}")
                target = candidates[0]
            target = target.resolve()
            if not target.is_relative_to(root_resolved):
                raise RuntimeError(f"libobs dependency escapes its bundle: {dependency}")
            if target == binary.resolve():  # the dylib's own install name
                continue
            if preserve_dependency:
                continue
            if target.is_relative_to(frameworks):
                relocated = f"@rpath/{target.relative_to(frameworks).as_posix()}"
            else:
                relative = os.path.relpath(target, binary.parent).replace(os.sep, "/")
                relocated = f"@loader_path/{relative}"
            if relocated != dependency:
                subprocess.run(
                    ["install_name_tool", "-change", dependency, relocated, str(binary)],
                    check=True,
                    capture_output=True,
                )
        # A mux helper copied next to the host must not retain the wheel-root
        # @loader_path/Frameworks search path. Normalize LC_RPATH as well as imports.
        load_commands = subprocess.run(
            ["otool", "-l", str(binary)],
            check=True,
            capture_output=True,
        ).stdout.decode("utf-8")
        paths = [
            line.strip()[5:].split(" (offset", 1)[0]
            for line in load_commands.splitlines()
            if line.strip().startswith("path ") and " (offset" in line
        ]
        relative = os.path.relpath(root / "Frameworks", binary.parent).replace(os.sep, "/")
        rpath = "@loader_path" if relative == "." else f"@loader_path/{relative}"
        for previous in paths:
            if previous != rpath:
                subprocess.run(
                    ["install_name_tool", "-delete_rpath", previous, str(binary)],
                    check=True,
                    capture_output=True,
                )
        if rpath not in paths:
            subprocess.run(
                ["install_name_tool", "-add_rpath", rpath, str(binary)],
                check=True,
                capture_output=True,
            )
        subprocess.run(["codesign", "--force", "--sign", "-", str(binary)], check=True, capture_output=True)
