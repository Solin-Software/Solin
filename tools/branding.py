"""Build desktop and installable web icons from the same vector artwork."""

import os
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image
from resvg_py import svg_to_bytes

_RESOURCES = Path("src/solin/resources")
_WINDOWS_SIZES = (16, 20, 24, 30, 32, 36, 40, 48, 60, 64, 72, 80, 96, 128, 256)


def _render(source: Path) -> Image.Image:
    data = svg_to_bytes(svg_path=str(source), width=1024, skip_system_fonts=True)
    with Image.open(BytesIO(data)) as image:
        if image.size != (1024, 1024) or image.getbbox() is None:
            raise ValueError(f"Expected nonempty square artwork: {source}")
        return image.convert("RGBA")


def _png(image: Image.Image, size: int) -> bytes:
    output = BytesIO()
    image.resize((size, size), Image.Resampling.LANCZOS).save(output, "PNG")
    return output.getvalue()


def _desktop(image: Image.Image, name: str) -> Iterator[tuple[str, bytes]]:
    output = BytesIO()
    image.save(output, "ICO", sizes=[(size, size) for size in _WINDOWS_SIZES])
    yield f"{name}.ico", output.getvalue()
    for size in (512, 1024):
        yield f"{name}-{size}.png", _png(image, size)


def _web(image: Image.Image) -> Iterator[tuple[str, bytes]]:
    for size in (192, 512):
        yield f"icon-{size}.png", _png(image, size)
    # Launchers apply their own masks. Keep the foreground inside the central safe circle.
    for name, size, extent in (("icon-maskable-512.png", 512, 360), ("apple-touch-icon.png", 180, 180)):
        tile = Image.new("RGB", (size, size), "#0d1117")
        mark = image.resize((extent, extent), Image.Resampling.LANCZOS)
        offset = (size - extent) // 2
        tile.paste(mark, (offset, offset), mark)
        yield name, _png(tile, size)


def icons(resources: Path) -> Iterator[tuple[Path, bytes]]:
    assets = resources / "assets"
    solin = _render(assets / "solin.svg")
    yield assets / "icon-96.png", _png(solin, 96)
    for name in ("icon", "playlist", "composition", "bible-theme", "profile"):
        image = solin if name == "icon" else _render(assets / f"{name}.svg")
        for filename, data in _desktop(image, name):
            yield assets / filename, data
    badge = _render(assets / "internet-badge.svg")
    for app, image in (("media", solin), ("timer", _render(assets / "timer.svg"))):
        directory = resources / "remote_control" / app / "icons"
        for prefix, artwork in (("", image), ("internet-", Image.alpha_composite(image, badge))):
            for filename, data in _web(artwork):
                yield directory / f"{prefix}{filename}", data


def generate(root: Path) -> list[str]:
    artifacts = []
    for target, data in icons(root / _RESOURCES):
        artifacts.append(target.relative_to(root).as_posix())
        if target.is_file() and target.read_bytes() == data:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=target.parent, delete_on_close=False) as stream:
            stream.write(data)
            stream.close()
            os.chmod(stream.name, 0o644)
            os.replace(stream.name, target)
    return artifacts
