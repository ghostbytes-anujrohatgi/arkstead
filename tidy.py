"""Floating songs: a song that came in on its own (a data disc's dump folder, not a whole album) goes under its artist,
Music/<shelf>/<Artist>/Unknown album/<Title>.<ext>, so it can be found by artist like everything else.

The artist comes from the song's tags when they are real, otherwise from its file name ("Foo Fighters - My Hero",
"(Aqua) My Oh My"). Spellings are matched to artist folders the archive already has. A song with no artist
anywhere stays where it is, to be identified by its sound. Only our own archive copies are ever moved here.
"""
import os, re, unicodedata
from paths import ARCHIVE

LOOSE = "Unknown album"
OLD_LOOSE = "Floating songs"     # the folder's name before 2026-12-08
_JUNK = re.compile(r"^\s*(_.*|unidentified|unknown( artist)?|various( artists)?|va|artist|track ?\d*|\?+|(cd|dvd|bd)-\d+)?\s*$", re.I)
_SQ = lambda s: re.sub(r"[\W_]", "", (s or "").lower()) or None     # keeps any script's letters ("林原めぐみ"); never an empty key


def good_artist(a):
    a = (a or "").strip()
    return "" if _JUNK.match(a) else a


_RIPTAG = re.compile(r"\s*(\[[^\]]*(torrent|tatty|rip|www\.|\.com|\.net|\.org|kbps|320|256|192)[^\]]*\]"
                     r"|\([^)]*(www\.|\.com\b|\.net\b|promo\s*@\d+|@\d{3})[^)]*\))", re.I)
_LABEL = re.compile(r"\s*\((ô|©|℗|\(c\)|\(p\))[^)]*\)?\s*$", re.I)        # "(ô Def Jam IDJMG)": a record-label note


def clean_stem(stem):
    """A file name without rip-group tags ("[Torrent Tatty]") or a trailing record-label note."""
    s = re.sub(r"_+", " ", unicodedata.normalize("NFC", stem))      # macOS file names spell "ô" as o + accent
    s = _RIPTAG.sub(" ", s)
    for _ in range(2): s = _LABEL.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


_FEAT = re.compile(r"\s+(?:ft\.?|feat\.?|featuring|duet with)\s+(.+)$", re.I)


def split_feat(artist, title):
    """("Plies", "Bust It Baby (feat. Ne-Yo)") from ("Plies ft. Ne-Yo", "Bust It Baby"): the song goes under the main artist."""
    m = _FEAT.search(artist or "")
    if not m or not artist[:m.start()].strip(): return artist, title
    guest = m.group(1).strip()
    if title and not re.search(r"\b(ft\.?|feat\.?|featuring)\s", title, re.I): title = "%s (feat. %s)" % (title, guest)
    return artist[:m.start()].strip(), title


def from_name(stem):
    """("Foo Fighters", "My Hero") from "Foo Fighters - My Hero", "(Aqua) My Oh My" or "03 - Blink 182 - Adam Song"."""
    s = clean_stem(stem)
    m = re.match(r"^\(([^)]{2,60})\)\s*(.+)$", s)
    if m: return m.group(1).strip(), m.group(2).strip()
    m = re.match(r"^(?:\d{1,3}\s*[-.]\s*)?(.+?)\s+-\s+(.+)$", s)
    if m and not m.group(1).isdigit(): return m.group(1).strip(), m.group(2).strip()
    m = re.match(r"^([A-Za-z][^-]*\s[^-]*?)-(?:\d{1,3}-)?([^-].+)$", s)      # "Billy Joel-We Didn't Start The Fire", "Vertical Horizon-03-Everything"
    if m: return m.group(1).strip(), m.group(2).strip()
    return "", ""


def known_artists():
    """Artist folders already in Music/, by lower-case and squashed spelling ("backstreetboys" -> "Backstreet Boys")."""
    out = {}
    import ruleset
    for shelf in ruleset.shelf_names():
        try: names = os.listdir(os.path.join(ARCHIVE, ruleset.folder("music"), shelf))
        except OSError: continue
        for n in sorted(names):
            if n.startswith((".", "_")) or n in (LOOSE, OLD_LOOSE): continue
            out.setdefault(n.lower(), n)
            if _SQ(n): out.setdefault(_SQ(n), n)
    return out


def nice_artist(a, known):
    a = re.sub(r"\s+", " ", re.sub(r"_+", " ", a)).strip(" -._")
    if re.match(r"^\(.*\)$", a): a = a[1:-1].strip()
    k = known.get(a.lower()) or known.get(_SQ(a))
    if k: return k
    m = re.match(r"^([^,\s]+),\s*([^,\s]+)$", a)          # "Withers, Bill" -> "Bill Withers" when that artist is known
    if m:
        k = known.get(("%s %s" % (m.group(2), m.group(1))).lower())
        if k: return k
    a = a.title() if a.islower() or (a.isupper() and len(a) > 4) or re.match(r"^[a-z][A-Z]", a) else a
    known.setdefault(a.lower(), a)
    if _SQ(a): known.setdefault(_SQ(a), a)     # the same artist spelled two ways in one batch
    return a


def song_home(tag_artist, tag_title, filename, known):
    """(artist, title, how) for a floating song, or None when no artist can be found."""
    tag_artist = None if tag_artist is None else str(tag_artist)      # tags read as numbers ("1999", "311")
    tag_title = None if tag_title is None else str(tag_title)
    stem = os.path.splitext(filename)[0]
    fa, ft = from_name(stem)
    if not fa and "," in stem:            # "Savage Garden, A Thousand Words": only when the part before the comma is a known artist
        left, right = [x.strip() for x in re.sub(r"_+", " ", stem).split(",", 1)]
        if right and (known.get(left.lower()) or known.get(_SQ(left))): fa, ft = left, right
    ta = good_artist(tag_artist)
    squashed = ta and " " not in ta and ta.islower() and len(ta) > 8      # "backstreetboys": a readable file name wins
    if ta and not (squashed and fa): artist, how = ta, "tags"
    elif fa: artist, how = fa, "file name"
    elif ta: artist, how = ta, "tags"
    else: return None
    t = re.sub(r"\.(mp3|flac|m4a|wav|ogg|opus|aac|wma)$", "", (tag_title or "").strip(), flags=re.I)
    if not t or _SQ(t) == _SQ(stem) or how == "file name": t = ft or t or stem
    t = re.sub(r"\s+", " ", clean_stem(t)).strip(" ._-") or stem
    if t.islower(): t = t[:1].upper() + t[1:]
    artist, t = split_feat(artist, t)
    return nice_artist(artist, known), t, how
