# -*- coding: utf-8 -*-
"""用纯 Python 生成 MCL.ico（草方块风格图标，无外部依赖）"""
import struct
import zlib


def _png_chunk(typ, data):
    return struct.pack(">I", len(data)) + typ + data + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF)


def make_png(w, h, pixel_fn):
    raw = bytearray()
    for y in range(h):
        raw.append(0)  # filter: none
        for x in range(w):
            r, g, b, a = pixel_fn(x, y)
            raw.extend((r, g, b, a))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), 9)
    return (b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", idat)
            + _png_chunk(b"IEND", b""))


def grass_block(x, y, w, h):
    """像素化草方块：顶部草绿+噪点，底部泥土棕"""
    def noise(x, y, salt):
        import hashlib
        return hashlib.md5(f"{x},{y},{salt}".encode()).digest()[0] / 255.0

    # 边框
    if x < 1 or y < 1 or x >= w - 1 or y >= h - 1:
        return (20, 24, 28, 255)
    top = int(h * 0.45)
    if y < top:
        n = noise(x, y, 7)
        if n < 0.12:
            base = (46, 124, 22)
        elif n > 0.9:
            base = (122, 208, 74)
        else:
            base = (82, 162, 42)
        # 上沿亮色
        if y == 1:
            base = (130, 210, 90)
        return base + (255,)
    else:
        n = noise(x, y, 13)
        if n < 0.15:
            base = (74, 46, 28)
        elif n > 0.88:
            base = (156, 112, 66)
        else:
            base = (122, 84, 52)
        # 草皮过渡行
        if y == top or y == top + 1:
            base = (94, 110, 44)
        return base + (255,)


def build_ico(path, sizes=(32, 256)):
    pngs = []
    for s in sizes:
        pngs.append(make_png(s, s, lambda x, y, s=s: grass_block(x, y, s, s)))
    count = len(pngs)
    header = struct.pack("<HHH", 0, 1, count)
    entries = b""
    offset = 6 + 16 * count
    for s, png in zip(sizes, pngs):
        dim = 0 if s >= 256 else s
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
    with open(path, "wb") as f:
        f.write(header + entries + b"".join(pngs))


if __name__ == "__main__":
    import os
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "MCL.ico")
    build_ico(out)
    print("icon written:", out, os.path.getsize(out), "bytes")
