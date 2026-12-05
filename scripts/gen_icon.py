"""由矢量母版生成桌面、安装器与网站的图标。"""

import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
SITE = ROOT / "site"
LOGO = ASSETS / "ctrltranslate-logo.svg"
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


def render(logo: QSvgRenderer, size: int) -> bytes:
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    logo.render(painter)
    painter.end()

    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(buffer, "PNG"):
        raise RuntimeError(f"Could not render the {size}px application icon.")
    return bytes(buffer.data())


def write_ico(pngs: list[tuple[int, bytes]], path: Path) -> None:
    header = struct.pack("<HHH", 0, 1, len(pngs))
    entries = b""
    offset = 6 + 16 * len(pngs)
    blobs = b""
    for size, data in pngs:
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        blobs += data
        offset += len(data)
    path.write_bytes(header + entries + blobs)


def main() -> None:
    source = LOGO.read_bytes()
    logo = QSvgRenderer(QByteArray(source))
    if not logo.isValid() or logo.viewBox().width() != logo.viewBox().height():
        raise ValueError(f"Expected a valid square SVG: {LOGO}")

    pngs = [(size, render(logo, size)) for size in ICON_SIZES]
    png256 = pngs[-1][1]
    write_ico(pngs, ASSETS / "icon.ico")
    (ASSETS / "icon.png").write_bytes(png256)
    (SITE / "icon.svg").write_bytes(source)
    (SITE / "icon.png").write_bytes(png256)
    print(f"Rendered {len(pngs)} ICO sizes and updated the desktop and site icons.")


if __name__ == "__main__":
    main()
