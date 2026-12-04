"""Generates lockin.ico and lockin.png (violet tile, white padlock with a check). Stdlib only."""
import math
import struct
import zlib
from pathlib import Path

VIOLET = (139, 124, 246)
WHITE = (255, 255, 255)


def rounded_rect(x, y, x0, y0, x1, y1, r):
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def seg_dist(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def sample(u, v):
    """u, v in 0..1. Returns RGBA."""
    if not rounded_rect(u, v, 0.02, 0.02, 0.98, 0.98, 0.22):
        return (0, 0, 0, 0)
    # shackle: half ring above the body
    cx, cy, r = 0.5, 0.40, 0.15
    d = math.hypot(u - cx, v - cy)
    shackle = (abs(d - r) < 0.045 and v <= cy) or (abs(u - (cx - r)) < 0.045 and cy <= v <= 0.5) \
        or (abs(u - (cx + r)) < 0.045 and cy <= v <= 0.5)
    body = rounded_rect(u, v, 0.25, 0.46, 0.75, 0.82, 0.06)
    if body:
        check = min(seg_dist(u, v, 0.37, 0.64, 0.46, 0.72), seg_dist(u, v, 0.46, 0.72, 0.63, 0.55))
        return (*VIOLET, 255) if check < 0.035 else (*WHITE, 255)
    if shackle:
        return (*WHITE, 255)
    return (*VIOLET, 255)


def render(size, ss=3):
    rows = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(ss):
                for sx in range(ss):
                    r, g, b, a = sample((x + (sx + .5) / ss) / size, (y + (sy + .5) / ss) / size)
                    acc[0] += r * a; acc[1] += g * a; acc[2] += b * a; acc[3] += a
            a = acc[3]
            px = (0, 0, 0, 0) if a == 0 else (acc[0] // a, acc[1] // a, acc[2] // a, a // (ss * ss))
            row += bytes(px)
        rows.append(bytes(row))
    return rows


def png(size):
    rows = render(size)
    raw = b"".join(b"\x00" + r for r in rows)

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def ico(sizes=(16, 32, 48, 256)):
    images = [png(s) for s in sizes]
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for s, data in zip(sizes, images):
        out += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return out + b"".join(images)


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    (here / "lockin.ico").write_bytes(ico())
    (here / "lockin.png").write_bytes(png(128))
    print("wrote lockin.ico and lockin.png")
