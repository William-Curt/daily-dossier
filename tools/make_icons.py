#!/usr/bin/env python3
"""Draw the app icon (a sheet of headlines: one red lead bar, a double rule,
black lines) as PNG files in site/icons/. Run once; the PNGs are kept in git.

Uses only the standard library: a PNG is a small header plus zlib-compressed
rows of pixels, so plain rectangles need no image library."""

import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "site" / "icons"
WHITE, INK, RED = (255, 255, 255), (21, 23, 26), (196, 22, 28)

# (x0, y0, x1, y1, colour) as fractions of the icon's width. Everything sits
# well inside the middle 80%, so phones that crop icons to a circle keep it all.
SHAPES = [
    (0.20, 0.24, 0.80, 0.34, RED),
    (0.20, 0.41, 0.80, 0.43, INK),
    (0.20, 0.45, 0.80, 0.47, INK),
    (0.20, 0.54, 0.74, 0.59, INK),
    (0.20, 0.64, 0.80, 0.69, INK),
    (0.20, 0.74, 0.62, 0.79, INK),
]


def pixel(x: float, y: float):
    for x0, y0, x1, y1, colour in SHAPES:
        if x0 <= x < x1 and y0 <= y < y1:
            return colour
    return WHITE


def png(size: int) -> bytes:
    rows = bytearray()
    for j in range(size):
        rows.append(0)  # PNG filter type 0 (none) at the start of every row
        for i in range(size):
            rows.extend(pixel((i + 0.5) / size, (j + 0.5) / size))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)  # 8-bit RGB
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b"")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, size in [("icon-512.png", 512), ("icon-192.png", 192), ("apple-touch-icon.png", 180)]:
        (OUT / name).write_bytes(png(size))
        print("wrote", OUT / name)
