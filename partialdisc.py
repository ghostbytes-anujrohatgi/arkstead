"""Partly-read data discs: use what was read now, finish later.

ddrescue keeps a map of which parts of a disc it has read ('+') and which it couldn't or hasn't yet. When a
disc is damaged (or you stop it), the image still has holes. Those holes are filled with a marker block, so a
file that runs through a hole can be recognised by its contents on any filesystem (ISO 9660, Joliet, UDF, HFS):
such files are left out of the catalogue, everything fully read is catalogued as normal. Re-inserting the disc
resumes ddrescue from the map (only the holes are read again), and the next scan picks up files that are now
complete.
"""
import os, re

# One 512-byte block. Filesystems on discs place file data on 512-byte (usually 2048-byte) boundaries,
# so a hole always shows up inside a file as whole copies of this block.
HEAD = b"\x00ARKSTEAD-UNREAD-SECTOR\x00"
MARKER = (HEAD + b"This part of the disc could not be read (yet). " * 11)[:511] + b"\n"
assert len(MARKER) == 512


def parse_map(mapf, size=0):
    """[(pos, length, status)] from a ddrescue map, clamped to the disc size (the last line runs 'to the end')."""
    out = []
    with open(mapf, encoding="utf-8", errors="replace") as f:
        txt = f.read()
    if not size:
        m = re.search(r"-s (\d+)", txt)
        size = int(m.group(1)) if m else 0
    lines = [l for l in txt.splitlines() if l.strip() and not l.startswith("#")]
    for l in lines[1:]:
        p = l.split()
        if len(p) < 3: continue
        a, n = int(p[0], 16), int(p[1], 16)
        if size:
            if a >= size: continue
            n = min(n, size - a)
        if n > 0: out.append((a, n, p[2]))
    return out, size


def map_size(mapf):
    try:
        with open(mapf, encoding="utf-8", errors="replace") as f:
            m = re.search(r"-s (\d+)", f.read(4096))
        return int(m.group(1)) if m else 0
    except OSError:
        return 0


def summary(mapf, size=0):
    areas, size = parse_map(mapf, size)
    rescued = sum(n for _, n, s in areas if s == "+")
    total = size or sum(n for _, n, _ in areas) or 1
    bad = sum(n for _, n, s in areas if s in "-/*")
    return {"size": total, "rescued": rescued, "unread": max(0, total - rescued), "bad": bad,
            "bad_areas": sum(1 for _, n, s in areas if s in "-/*"),
            "pct": round(100.0 * rescued / total, 1)}


def is_read(mapf, start, length):
    """True if every byte in [start, start+length) is marked as read in the map."""
    areas, _ = parse_map(mapf)
    end = start + length
    covered = sum(min(end, a + n) - max(start, a) for a, n, s in areas if s == "+" and a < end and a + n > start)
    return covered >= length


def _fill(f, start, length):
    """Write marker blocks over [start, start+length) of an open file (start is sector-aligned)."""
    f.seek(start)
    block = MARKER * 128                     # 64 KB
    left = length
    while left > 0:
        k = min(left, len(block))
        f.write(block[:k]); left -= k


def mark_unread(iso, mapf, size):
    """2048-byte images: fill every part the map doesn't have as read with the marker, and make the file
    full-size, so the image mounts and holes are recognisable. ddrescue overwrites them when it reads them later."""
    areas, size = parse_map(mapf, size)
    marked = 0
    with open(iso, "r+b" if os.path.exists(iso) else "w+b") as f:
        for a, n, s in areas:
            if s != "+":
                _fill(f, a, n); marked += n
        f.seek(0, 2)
        if size and f.tell() < size:
            _fill(f, f.tell(), size - f.tell())
        f.flush(); os.fsync(f.fileno())
    return marked


SYNC = b"\x00" + b"\xff" * 10 + b"\x00"


def raw_to_iso(binf, iso, sectors=0):
    """2352-byte raw CD sectors -> 2048-byte user data (Mode 1 at offset 16, Mode 2 Form 1 at 24).
    Sectors without a sync header (not read, or audio) get the marker, so offsets stay correct and holes
    are recognisable; if the raw copy stops early the rest of the image is marker too."""
    n = 0
    hole = MARKER * 4
    with open(binf, "rb") as fi, open(iso + ".partial", "wb") as fo:
        while True:
            sec = fi.read(2352)
            if len(sec) < 2352: break
            if sec[:12] == SYNC and sec[15] == 1: fo.write(sec[16:2064])
            elif sec[:12] == SYNC and sec[15] == 2: fo.write(sec[24:2072])
            else: fo.write(hole)
            n += 1
        while n < sectors:
            fo.write(hole); n += 1
        fo.flush(); os.fsync(fo.fileno())
    os.replace(iso + ".partial", iso)
    return n


def file_has_hole(path):
    """Does this file contain marker data (i.e. a part of the disc that wasn't read)?"""
    keep = len(HEAD) - 1
    tail = b""
    try:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk: break
                buf = tail + chunk
                if HEAD in buf: return True
                tail = buf[-keep:]
        # a file shorter than one block that sits inside a hole holds just the start of the marker
        size = os.path.getsize(path)
        if 8 <= size < 512 or (size % 512 and size % 512 >= 8):
            with open(path, "rb") as f:
                f.seek(size - size % 512)
                rest = f.read()
            if rest and MARKER.startswith(rest): return True
    except OSError:
        return True                          # unreadable from the image: certainly not complete
    return False


def file_read_pct(path):
    """How much of a file came off the disc: the share of its 2048-byte sectors that aren't the unread marker."""
    hole, size, bad = MARKER * 4, 0, 0
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            while True:
                b = f.read(2048)
                if not b: break
                if b == hole[:len(b)]: bad += len(b)
    except OSError:
        return 0.0
    return round(100.0 * (1 - bad / size), 1) if size else 0.0


def find_incomplete(root):
    """Relative paths of files under root that run through a part of the disc not read yet."""
    bad = []
    for dp, dns, fns in os.walk(root):
        dns.sort()
        for fn in sorted(fns):
            full = os.path.join(dp, fn)
            if os.path.islink(full): continue
            if file_has_hole(full):
                bad.append(os.path.relpath(full, root))
    return bad
