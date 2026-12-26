"""Compile Finder icons with Apple's encoder and check the decoded representations."""

import argparse
import subprocess
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage


def _representations() -> Iterator[tuple[str, int]]:
    for points in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            suffix = "@2x" if scale == 2 else ""
            yield f"icon_{points}x{points}{suffix}.png", points * scale


def _artwork(source: Path) -> QImage:
    image = QImage(str(source))
    if image.width() < 512 or image.width() != image.height() or not image.hasAlphaChannel():
        raise ValueError(f"Expected square artwork with alpha at least 512 px wide: {source}")
    return image.convertToFormat(QImage.Format.Format_RGBA8888_Premultiplied)


def write_iconset(source: Path, folder: Path) -> None:
    image = _artwork(source)
    folder.mkdir()
    for name, pixels in _representations():
        scaled = image.scaledToWidth(pixels, Qt.TransformationMode.SmoothTransformation)
        if not scaled.save(str(folder / name)):
            raise OSError(f"Cannot write {folder / name}")


def verify_iconset(source: Path, folder: Path) -> None:
    image = _artwork(source)
    for name, pixels in _representations():
        decoded = QImage(str(folder / name))
        if decoded.width() != pixels or decoded.height() != pixels or not decoded.hasAlphaChannel():
            raise ValueError(f"Missing or invalid icon representation: {name}")
        if pixels <= 64:
            # Finder's small icon can decode to noise even when the large artwork is correct.
            # Compare premultiplied channels so hidden RGB and alpha rounding do not matter.
            expected = image.scaledToWidth(pixels, Qt.TransformationMode.SmoothTransformation)
            actual = decoded.convertToFormat(expected.format())
            errors = (
                abs(a - b)
                for a, b in zip(bytes(actual.constBits()), bytes(expected.constBits()), strict=True)
            )
            if sum(errors) > 4 * expected.sizeInBytes():
                raise ValueError(f"Decoded icon differs from the artwork: {name}")


def compile_icon(source: Path, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        folder = Path(temporary) / "source.iconset"
        compiled = Path(temporary) / "compiled.icns"
        decoded = Path(temporary) / "decoded.iconset"
        write_iconset(source, folder)
        subprocess.run(["iconutil", "-c", "icns", "-o", compiled, folder], check=True)
        subprocess.run(["iconutil", "-c", "iconset", "-o", decoded, compiled], check=True)
        verify_iconset(source, decoded)
        compiled.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    compile_icon(args.source, args.output)
