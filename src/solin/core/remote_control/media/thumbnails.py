"""Encode only artwork resolved through the active profile's asset service."""

import asyncio
from dataclasses import dataclass

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QImageWriter, QPainter

from solin.core.media.assets.service import MediaAssetService


@dataclass(frozen=True, slots=True)
class ThumbnailSource:
    path: str
    kind: str
    artwork: str = ""

    async def load(self, assets: MediaAssetService) -> bytes | None:
        url = assets.url(self.path, self.kind, artwork=self.artwork)
        if url.isEmpty():
            return None
        ticket = assets.request(url)
        try:
            image = await asyncio.wrap_future(ticket)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if ticket.cancelled() and task is not None and not task.cancelling():
                return None
            raise
        if image.isNull():
            return None
        return await asyncio.to_thread(_encode, image)


def _encode(image: QImage) -> bytes | None:
    # Qt's JPEG writer retains source text fields. Publish only composited pixels.
    size = image.size()
    if size.width() > 640 or size.height() > 360:
        size.scale(640, 360, Qt.AspectRatioMode.KeepAspectRatio)
        size.setWidth(max(1, size.width()))
        size.setHeight(max(1, size.height()))
    pixels = QImage(size, QImage.Format.Format_RGB32)
    pixels.fill(0xFF0F141B)
    with QPainter(pixels) as painter:
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(pixels.rect(), image)
    buffer = QBuffer()
    writer = QImageWriter(buffer, b"JPEG")
    writer.setQuality(85)
    if buffer.open(QIODevice.OpenModeFlag.WriteOnly) and writer.write(pixels):
        return bytes(buffer.data().data())
    return None
