"""Make the program's icon files from the one source, the SVG of the phone page.

    python packaging/icons.py FOLDER

writes ``mediasift.ico`` for Windows and ``mediasift-<size>.png`` for Linux. They are made for
each build and not kept in the repository, so they cannot differ from their source.
"""

from __future__ import annotations

import argparse
import io
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

SOURCE = Path(__file__).resolve().parents[1] / "src/mediasift/web/static/icon.svg"
PNG_SIZES = (16, 24, 32, 48, 64, 128, 256, 512)
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 256)
"""What Windows asks for in lists, on the taskbar and on the desktop, at 100 to 200 percent."""


def draw(renderer: QSvgRenderer, size: int) -> Image.Image:
    """The icon at ``size`` pixels, drawn from the shapes and not made smaller from a picture."""
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    renderer.render(painter)
    painter.end()
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):  # type: ignore[call-overload]
        raise RuntimeError(f"the icon of {size} pixels cannot be written")
    with Image.open(io.BytesIO(bytes(data.data()))) as png:
        return png.convert("RGBA")


def make_icons(folder: Path) -> Path:
    """Write every icon file into ``folder``. Returns the ``.ico`` file."""
    renderer = QSvgRenderer(str(SOURCE))
    if not renderer.isValid():
        raise RuntimeError(f"{SOURCE} cannot be drawn")
    folder.mkdir(parents=True, exist_ok=True)
    for size in PNG_SIZES:
        draw(renderer, size).save(folder / f"mediasift-{size}.png", optimize=True)
    drawn = [draw(renderer, size) for size in ICO_SIZES]
    ico = folder / "mediasift.ico"
    drawn[-1].save(ico, sizes=[(size, size) for size in ICO_SIZES], append_images=drawn[:-1])
    return ico


def main() -> None:
    parser = argparse.ArgumentParser(description="Make the icon files of MediaSift.")
    parser.add_argument("folder", type=Path)
    print(make_icons(parser.parse_args().folder))


if __name__ == "__main__":
    main()
