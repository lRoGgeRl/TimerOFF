"""Сборка TimerOFF: генерация фирменного .ico и упаковка в один .exe через PyInstaller."""

from __future__ import annotations

import os
import struct
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QBuffer, QIODevice, QRectF, Qt  # noqa: E402
from PyQt6.QtGui import QColor, QGuiApplication, QImage, QPainter  # noqa: E402

from ui.icon_drawing import draw_stopwatch  # noqa: E402

ICON_SIZES: tuple[int, ...] = (16, 32, 48, 64, 256)
BASE_SIZE = 64
ASSETS_DIR = Path(__file__).resolve().parent / "build_assets"
ICON_PATH = ASSETS_DIR / "app.ico"
APP_NAME = "TimerOFF"
BRAND_ACCENT = QColor("#58A6FF")
BRAND_BG = QColor("#11151D")
HAND_COLOR = QColor("#F3F5F9")


def _render_png(size: int) -> bytes:
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)

    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(BRAND_BG)
    radius = size * 0.22
    painter.drawRoundedRect(QRectF(0, 0, size, size), radius, radius)

    scale = size / BASE_SIZE
    painter.scale(scale, scale)
    draw_stopwatch(painter, BRAND_ACCENT, HAND_COLOR)
    painter.end()

    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    data = bytes(buffer.data())
    buffer.close()
    return data


def generate_ico(path: Path = ICON_PATH) -> Path:
    """Собирает валидный ICO (заголовок + PNG-payloads) без сторонних библиотек."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pngs = [(size, _render_png(size)) for size in ICON_SIZES]

    header = struct.pack("<HHH", 0, 1, len(pngs))
    entries = bytearray()
    payload = bytearray()
    offset = 6 + 16 * len(pngs)
    for size, data in pngs:
        dimension = 0 if size >= 256 else size
        entries += struct.pack(
            "<BBBBHHII", dimension, dimension, 0, 0, 1, 32, len(data), offset
        )
        payload += data
        offset += len(data)

    path.write_bytes(bytes(header) + bytes(entries) + bytes(payload))
    return path


def build_exe(icon_path: Path = ICON_PATH) -> None:
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconsole",
        "--onefile",
        "--clean",
        "--noconfirm",
        "--name",
        APP_NAME,
        "--hidden-import=PyQt6.sip",
        "--hidden-import=segno",
        "--exclude-module=PyQt6.QtQml",
        "--exclude-module=PyQt6.QtQuick",
        "--exclude-module=PyQt6.QtSql",
        "--exclude-module=PyQt6.QtTest",
        "--exclude-module=PyQt6.QtXml",
        "--exclude-module=PyQt6.QtPdf",
        "--exclude-module=unittest",
        "--exclude-module=pydoc",
        "--exclude-module=doctest",
        "--exclude-module=tkinter",
        "--exclude-module=xmlrpc",
        "--icon",
        str(icon_path),
        "main.py",
    ]
    subprocess.run(
        command,
        check=True,
        cwd=Path(__file__).resolve().parent,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def main() -> int:
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    icon_path = generate_ico()
    size = icon_path.stat().st_size
    print(f"Icon generated: {icon_path} ({size} bytes)")
    build_exe(icon_path)
    exe_path = Path(__file__).resolve().parent / "dist" / f"{APP_NAME}.exe"
    if exe_path.exists():
        print(f"Executable built: {exe_path} ({exe_path.stat().st_size} bytes)")
    del app
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
