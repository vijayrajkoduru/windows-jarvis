"""Make jarvis.ico from jarvis.png, and from jarvis-small.png (bolder, fewer
parts) for the sizes up to 32 px. draw_icon.py draws both, at 512 px.

Every image in the .ico is a 32-bit BMP (straight alpha, bottom-up, empty
mask), so the app can read the pixels without a PNG decoder
(overlay_model::icon_bgra) and build.rs can embed them as the program's icon.
Run from anywhere with a Python that has Pillow:

    python clients/windows/assets/make_ico.py
"""

import struct
from pathlib import Path

from PIL import Image, ImageFilter

HERE = Path(__file__).resolve().parent
SIZES = (16, 20, 24, 32, 40, 48, 64, 256)


def bmp(im: Image.Image) -> bytes:
    size = im.width
    mask_row = (size + 31) // 32 * 4
    head = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, size * size * 4 + mask_row * size, 0, 0, 0, 0)
    rows = []
    for y in range(size - 1, -1, -1):
        row = im.crop((0, y, size, y + 1)).tobytes("raw", "BGRA")
        rows.append(row)
    return head + b"".join(rows) + bytes(mask_row * size)


def image(master: Image.Image, size: int) -> Image.Image:
    im = master.resize((size, size), Image.Resampling.LANCZOS)
    if 32 < size <= 48:
        im = im.filter(ImageFilter.UnsharpMask(radius=0.6, percent=60, threshold=1))
    return im


def main() -> None:
    full, small = (Image.open(HERE / name).convert("RGBA") for name in ("jarvis.png", "jarvis-small.png"))
    images = [bmp(image(small if s <= 32 else full, s)) for s in SIZES]
    out = struct.pack("<HHH", 0, 1, len(SIZES))
    offset = 6 + 16 * len(SIZES)
    for s, data in zip(SIZES, images):
        side = 0 if s >= 256 else s
        out += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    out += b"".join(images)
    (HERE / "jarvis.ico").write_bytes(out)
    print(f"wrote jarvis.ico ({len(out)} bytes, sizes {', '.join(map(str, SIZES))})")


if __name__ == "__main__":
    main()
