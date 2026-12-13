"""Draws Control's icons (an ark: a hull with a roof) as PNGs, no outside packages. Run: python3 make_icons.py"""
import struct, zlib, os

HULL = [(0.10, 0.56), (0.90, 0.56), (0.74, 0.84), (0.26, 0.84)]
HOUSE = [(0.26, 0.56), (0.26, 0.38), (0.50, 0.18), (0.74, 0.38), (0.74, 0.56)]
DOOR = [(0.44, 0.56), (0.44, 0.42), (0.56, 0.42), (0.56, 0.56)]

def inside(poly, x, y):
    c = False
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i], poly[i - 1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1: c = not c
    return c

def cover(x, y, n, ss=4):
    hit = 0
    for i in range(ss):
        for j in range(ss):
            px, py = (x + (i + .5) / ss) / n, (y + (j + .5) / ss) / n
            if (inside(HULL, px, py) or inside(HOUSE, px, py)) and not inside(DOOR, px, py): hit += 1
    return hit / ss / ss

def png(path, n, fg, bg=None, radius=0.22):
    rows = []
    for y in range(n):
        r = bytearray([0])
        for x in range(n):
            a = cover(x, y, n)
            if bg:      # app icon: rounded square background
                cx, cy, rr = min(x + .5, n - x - .5), min(y + .5, n - y - .5), radius * n
                inbg = not (cx < rr and cy < rr and (rr - cx) ** 2 + (rr - cy) ** 2 > rr * rr)
                col = [round(bg[k] * (1 - a) + fg[k] * a) for k in range(3)]
                r += bytes(col + [255 if inbg else 0])
            else:       # tray: black shape on clear, macOS tints it (template image)
                r += bytes(fg + [round(255 * a)])
        rows.append(bytes(r))
    raw = zlib.compress(b"".join(rows), 9)
    ch = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0)) + ch(b"IDAT", raw) + ch(b"IEND", b""))

here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
for n, name in ((32, "32x32.png"), (128, "128x128.png"), (256, "128x128@2x.png"), (512, "icon.png")):
    png(os.path.join(here, name), n, [245, 241, 230], [38, 70, 83])
png(os.path.join(here, "tray.png"), 44, [0, 0, 0])

# Windows icon: an .ico holding PNG images (Windows Vista and later read these)
sizes = [(32, "32x32.png"), (128, "128x128.png"), (256, "128x128@2x.png")]
blobs = [open(os.path.join(here, f), "rb").read() for _, f in sizes]
head = struct.pack("<HHH", 0, 1, len(sizes)); off = 6 + 16 * len(sizes); ents = b""
for (n, _), b in zip(sizes, blobs):
    ents += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(b), off); off += len(b)
with open(os.path.join(here, "icon.ico"), "wb") as f: f.write(head + ents + b"".join(blobs))
