"""Генерирует иконки расширения (красный скруглённый квадрат с белой стрелкой вниз).
Без внешних библиотек: PNG собирается вручную через zlib."""
import struct
import sys
import zlib
from pathlib import Path

RED = (204, 0, 0)
WHITE = (255, 255, 255)


def inside_rounded(x, y, size, r):
    cx = min(max(x, r), size - r)
    cy = min(max(y, r), size - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def inside_arrow(x, y):
    # координаты нормированы к 0..1
    shaft = 0.42 <= x <= 0.58 and 0.18 <= y <= 0.55
    tip = 0.50 <= y <= 0.74 and abs(x - 0.5) <= (0.74 - y) * 1.15
    bar = 0.20 <= x <= 0.80 and 0.80 <= y <= 0.88
    return shaft or tip or bar


def render(size):
    ss = 4  # суперсэмплинг для сглаживания
    rows = []
    for py in range(size):
        row = bytearray([0])
        for px in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(ss):
                for sx in range(ss):
                    x = (px + (sx + 0.5) / ss)
                    y = (py + (sy + 0.5) / ss)
                    if not inside_rounded(x, y, size, size * 0.22):
                        continue
                    col = WHITE if inside_arrow(x / size, y / size) else RED
                    acc[0] += col[0]
                    acc[1] += col[1]
                    acc[2] += col[2]
                    acc[3] += 255
            n = ss * ss
            a = acc[3] // n
            if a:
                cover = acc[3] / 255
                row += bytes([int(acc[0] / cover), int(acc[1] / cover), int(acc[2] / cover), a])
            else:
                row += b"\0\0\0\0"
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag, data):
        c = tag + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent.parent / "extension" / "icons")
    out.mkdir(parents=True, exist_ok=True)
    for s in (16, 32, 48, 128):
        (out / f"{s}.png").write_bytes(render(s))
    print("icons ->", out)

    # иконка для host.exe (ICO с PNG внутри)
    if len(sys.argv) > 2:
        sizes = (16, 32, 48, 256)
        pngs = [render(s) for s in sizes]
        header = struct.pack("<HHH", 0, 1, len(sizes))
        offset = 6 + 16 * len(sizes)
        entries = b""
        for s, data in zip(sizes, pngs):
            entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset)
            offset += len(data)
        Path(sys.argv[2]).write_bytes(header + entries + b"".join(pngs))
        print("ico ->", sys.argv[2])


if __name__ == "__main__":
    main()
