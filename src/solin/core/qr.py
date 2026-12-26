"""Worker-safe QR image encoding for local Qt views."""


def qr_image(address: str) -> str:
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImage, QImageWriter
    from qrcode import QRCode

    code = QRCode(border=4)
    code.add_data(address)
    matrix = code.get_matrix()
    side = len(matrix)
    pixels = bytes(0 if dark else 255 for row in matrix for dark in row)
    image = QImage(pixels, side, side, side, QImage.Format.Format_Grayscale8)
    buffer = QBuffer()
    if buffer.open(QIODevice.OpenModeFlag.WriteOnly) and QImageWriter(buffer, b"png").write(
        image.scaled(side * 6, side * 6)
    ):
        return "data:image/png;base64," + bytes(buffer.data().toBase64().data()).decode("ascii")
    return ""
