"""QR codes in plain Python (no packages): text in, a square grid of dark/light modules out.

The method is the standard one (ISO/IEC 18004), laid out the way Project Nayuki's MIT-licensed
"QR Code generator library" lays it out, so each step can be checked against it: byte mode
(UTF-8), error correction level L or M, versions 1 to 40, all eight masks tried and the one
with the lowest penalty kept.

    m = encode("hello")          # list of rows, True = dark
    svg_rects(m, x, y, size)     # SVG for drawing it
"""

# error correction codewords per block, and number of blocks, by level and version (index 0 unused)
_ECC = {
    "L": [-1, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28, 28, 28, 30, 30, 26, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30],
    "M": [-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28],
}
_BLOCKS = {
    "L": [-1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18, 19, 19, 20, 21, 22, 24, 25],
    "M": [-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16, 17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38, 40, 43, 45, 47, 49],
}
_FORMAT_BITS = {"L": 1, "M": 0}


def _raw_modules(ver):
    """Modules left for data (and error correction) once the fixed patterns are placed."""
    r = (16 * ver + 128) * ver + 64
    if ver >= 2:
        n = ver // 7 + 2
        r -= (25 * n - 10) * n - 55
        if ver >= 7: r -= 36
    return r


def data_codewords(ver, ecl):
    return _raw_modules(ver) // 8 - _ECC[ecl][ver] * _BLOCKS[ecl][ver]


ALNUM = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"


def _alnum_cc(ver): return 9 if ver < 10 else 11 if ver < 27 else 13
def _num_cc(ver): return 10 if ver < 10 else 12 if ver < 27 else 14
def _byte_cc(ver): return 8 if ver < 10 else 16


def _segments(text):
    """Split into QR segments: an alphanumeric head and a long run of digits go as two (digits pack at 3.3 bits)."""
    if isinstance(text, (bytes, bytearray)): return [("byte", bytes(text))]
    import re as _re
    m = _re.match(r"^([0-9A-Z $%*+\-./:]*?)(\d{24,})$", text)
    if m:
        return ([("alnum", m.group(1))] if m.group(1) else []) + [("num", m.group(2))]
    if text.isdigit(): return [("num", text)]
    if all(ch in ALNUM for ch in text): return [("alnum", text)]
    return [("byte", text.encode("utf-8"))]


def _seg_bits(segs, ver):
    n = 0
    for mode, d in segs:
        if mode == "num": n += 4 + _num_cc(ver) + len(d) // 3 * 10 + {0: 0, 1: 4, 2: 7}[len(d) % 3]
        elif mode == "alnum": n += 4 + _alnum_cc(ver) + len(d) // 2 * 11 + (6 if len(d) % 2 else 0)
        else: n += 4 + _byte_cc(ver) + len(d) * 8
    return n


def fits(text, ver, ecl="M"):
    return _seg_bits(_segments(text), ver) <= data_codewords(ver, ecl) * 8


def digits_for(nbytes): 
    """Decimal digits needed for nbytes of data (plus the leading marker byte)."""
    import math
    return math.floor((nbytes + 1) * 8 * math.log10(2)) + 1


def bytes_to_digits(b):
    import sys as _s
    if hasattr(_s, "set_int_max_str_digits"): _s.set_int_max_str_digits(0)
    return str(int.from_bytes(b"\x01" + bytes(b), "big"))


def digits_to_bytes(d):
    import sys as _s
    if hasattr(_s, "set_int_max_str_digits"): _s.set_int_max_str_digits(0)
    n = int(d); b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    if not b or b[0] != 1: raise ValueError("that isn't a whole Arkstead code")
    return b[1:]


def capacity(ver, ecl="M", alnum=False):
    """Bytes of text that fit (byte mode), or characters in alphanumeric mode."""
    if alnum:
        bits = data_codewords(ver, ecl) * 8 - 4 - _alnum_cc(ver)
        return bits // 11 * 2 + (1 if bits % 11 >= 6 else 0)
    return (data_codewords(ver, ecl) * 8 - 4 - (8 if ver < 10 else 16)) // 8


# ---- Reed-Solomon over GF(256), polynomial 0x11D
def _mul(x, y):
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z & 0xFF


def _rs_divisor(deg):
    res = [0] * (deg - 1) + [1]
    root = 1
    for _ in range(deg):
        for j in range(deg):
            res[j] = _mul(res[j], root)
            if j + 1 < deg: res[j] ^= res[j + 1]
        root = _mul(root, 0x02)
    return res


def _rs_remainder(data, div):
    res = [0] * len(div)
    for b in data:
        f = b ^ res.pop(0)
        res.append(0)
        for i, c in enumerate(div):
            res[i] ^= _mul(c, f)
    return res


def _alignment(ver):
    if ver == 1: return []
    n = ver // 7 + 2
    step = 26 if ver == 32 else (ver * 4 + n * 2 + 1) // (n * 2 - 2) * 2
    res = [6]
    pos = ver * 4 + 17 - 7
    for _ in range(n - 1):
        res.insert(1, pos); pos -= step
    return res


class _Grid:
    def __init__(self, ver, ecl):
        self.ver, self.ecl = ver, ecl
        self.n = n = ver * 4 + 17
        self.m = [[False] * n for _ in range(n)]
        self.fn = [[False] * n for _ in range(n)]
        self._patterns()

    def set(self, x, y, dark):
        self.m[y][x] = dark; self.fn[y][x] = True

    def _patterns(self):
        n = self.n
        for i in range(n):
            self.set(6, i, i % 2 == 0); self.set(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < n and 0 <= y < n:
                        d = max(abs(dx), abs(dy))
                        self.set(x, y, d not in (2, 4))
        al = _alignment(self.ver)
        last = len(al) - 1
        for i, a in enumerate(al):
            for j, b in enumerate(al):
                if (i == 0 and j == 0) or (i == 0 and j == last) or (i == last and j == 0): continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self.set(a + dx, b + dy, max(abs(dx), abs(dy)) != 1)
        self._format(0)
        if self.ver >= 7:
            rem = self.ver
            for _ in range(12): rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
            bits = self.ver << 12 | rem
            for i in range(18):
                bit = (bits >> i) & 1 == 1
                a, b = n - 11 + i % 3, i // 3
                self.set(a, b, bit); self.set(b, a, bit)

    def _format(self, mask):
        data = _FORMAT_BITS[self.ecl] << 3 | mask
        rem = data
        for _ in range(10): rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        n = self.n
        g = lambda i: (bits >> i) & 1 == 1
        for i in range(6): self.set(8, i, g(i))
        self.set(8, 7, g(6)); self.set(8, 8, g(7)); self.set(7, 8, g(8))
        for i in range(9, 15): self.set(14 - i, 8, g(i))
        for i in range(8): self.set(n - 1 - i, 8, g(i))
        for i in range(8, 15): self.set(8, n - 15 + i, g(i))
        self.set(8, n - 8, True)

    def place(self, codewords):
        n, i = self.n, 0
        total = len(codewords) * 8
        right = n - 1
        while right >= 1:
            if right == 6: right = 5
            for vert in range(n):
                for j in range(2):
                    x = right - j
                    up = ((right + 1) & 2) == 0
                    y = n - 1 - vert if up else vert
                    if not self.fn[y][x] and i < total:
                        self.m[y][x] = (codewords[i >> 3] >> (7 - (i & 7))) & 1 == 1
                        i += 1
            right -= 2

    def apply_mask(self, mask):
        f = [lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
             lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
             lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
             lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0][mask]
        for y in range(self.n):
            for x in range(self.n):
                if not self.fn[y][x] and f(x, y): self.m[y][x] = not self.m[y][x]

    def penalty(self):
        n, m, res = self.n, self.m, 0
        for lines in (m, [list(c) for c in zip(*m)]):
            for row in lines:
                run, prev = 0, None
                for v in row:
                    if v == prev: run += 1
                    else:
                        if run >= 5: res += run - 2
                        run, prev = 1, v
                if run >= 5: res += run - 2
                s = "".join("1" if v else "0" for v in row)
                for pat in ("10111010000", "00001011101"):
                    i = s.find(pat)
                    while i != -1:
                        res += 40; i = s.find(pat, i + 1)
        for y in range(n - 1):
            for x in range(n - 1):
                v = m[y][x]
                if v == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]: res += 3
        dark = sum(sum(r) for r in m)
        k = (abs(dark * 20 - n * n * 10) + n * n - 1) // (n * n) - 1
        return res + k * 10


def encode(text, ecl="M", max_version=40):
    """The QR code for `text` as rows of booleans (True = dark), smallest version that fits."""
    segs = _segments(text)
    for ver in range(1, max_version + 1):
        if _seg_bits(segs, ver) <= data_codewords(ver, ecl) * 8: break
    else:
        raise ValueError("too much for a QR code (%d bits; %d fit)" % (_seg_bits(segs, max_version), data_codewords(max_version, ecl) * 8))
    put = lambda v, n: [(v >> i) & 1 for i in range(n - 1, -1, -1)]
    bits = []
    for mode, d in segs:
        if mode == "num":      # 0001, length, 3 digits in 10 bits (2 in 7, 1 in 4)
            bits += [0, 0, 0, 1] + put(len(d), _num_cc(ver))
            for i in range(0, len(d), 3):
                g = d[i:i + 3]; bits += put(int(g), {3: 10, 2: 7, 1: 4}[len(g)])
        elif mode == "alnum":  # 0010, length, pairs in 11 bits, a last single in 6
            bits += [0, 0, 1, 0] + put(len(d), _alnum_cc(ver))
            for i in range(0, len(d) - 1, 2): bits += put(ALNUM.index(d[i]) * 45 + ALNUM.index(d[i + 1]), 11)
            if len(d) % 2: bits += put(ALNUM.index(d[-1]), 6)
        else:                  # 0100 (bytes), length, data
            bits += [0, 1, 0, 0] + put(len(d), _byte_cc(ver))
            for b in d: bits += put(b, 8)
    cap = data_codewords(ver, ecl) * 8
    bits += [0] * min(4, cap - len(bits))
    bits += [0] * (-len(bits) % 8)
    cw = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(cw) < cap // 8:
        cw.append(pad); pad ^= 0xEC ^ 0x11
    # split into blocks, add error correction, interleave
    nb, ecc = _BLOCKS[ecl][ver], _ECC[ecl][ver]
    raw = _raw_modules(ver) // 8
    short_n, short_len = nb - raw % nb, raw // nb
    div = _rs_divisor(ecc)
    blocks, k = [], 0
    for i in range(nb):
        dl = short_len - ecc + (0 if i < short_n else 1)
        d = cw[k:k + dl]; k += dl
        e = _rs_remainder(d, div)
        if i < short_n: d = d + [None]
        blocks.append(d + e)
    out = []
    for i in range(len(blocks[0])):
        for j, b in enumerate(blocks):
            if i != short_len - ecc or j >= short_n:
                out.append(b[i])
    g = _Grid(ver, ecl)
    g.place(out)
    best, best_p = 0, None
    for mask in range(8):
        g.apply_mask(mask); g._format(mask)
        p = g.penalty()
        if best_p is None or p < best_p: best, best_p = mask, p
        g.apply_mask(mask)
    g.apply_mask(best); g._format(best)
    return g.m


def base45(b):
    """RFC 9285: bytes as QR alphanumeric characters (what EU health certificates use)."""
    out = []
    for i in range(0, len(b) - 1, 2):
        n = b[i] * 256 + b[i + 1]
        out += [ALNUM[n % 45], ALNUM[n // 45 % 45], ALNUM[n // 2025]]
    if len(b) % 2:
        out += [ALNUM[b[-1] % 45], ALNUM[b[-1] // 45]]
    return "".join(out)


def unbase45(s):
    s = s.strip().upper(); out = bytearray()
    try:
        for i in range(0, len(s), 3):
            ch = s[i:i + 3]
            v = sum(ALNUM.index(c) * 45 ** k for k, c in enumerate(ch))
            if len(ch) == 3:
                if v > 0xFFFF: raise ValueError
                out += bytes([v >> 8, v & 0xFF])
            elif len(ch) == 2:
                if v > 0xFF: raise ValueError
                out.append(v)
            else: raise ValueError
    except ValueError:
        raise ValueError("that isn't a whole Arkstead code")
    return bytes(out)


def fit_lines(head, lines, tail_fmt, ecl="M", max_version=25):
    """As many of `lines` as fit in one QR code after `head`; the rest are summed up with tail_fmt % left."""
    cap = capacity(max_version, ecl)
    out = list(head)
    for i, ln in enumerate(lines):
        left = len(lines) - i - 1
        trial = "\n".join(out + [ln] + ([tail_fmt % left] if left else []))
        if len(trial.encode("utf-8")) > cap:
            out.append(tail_fmt % (len(lines) - i))
            return "\n".join(out), i
        out.append(ln)
    return "\n".join(out), len(lines)


def svg_rects(m, x, y, size, dark="#000", light="#fff", quiet=4):
    """SVG for the code: a light square (with the quiet border) and one path of dark modules."""
    n = len(m) + 2 * quiet
    s = size / n
    d = []
    for r, row in enumerate(m):
        c = 0
        while c < len(row):
            if row[c]:
                c0 = c
                while c < len(row) and row[c]: c += 1
                d.append("M%.2f %.2fh%.2fv%.2fh-%.2fz" % (x + (c0 + quiet) * s, y + (r + quiet) * s, (c - c0) * s, s, (c - c0) * s))
            else:
                c += 1
    return ('<rect x="%.2f" y="%.2f" width="%.2f" height="%.2f" fill="%s"/>' % (x, y, size, size, light) +
            '<path d="%s" fill="%s" shape-rendering="crispEdges"/>' % ("".join(d), dark))
