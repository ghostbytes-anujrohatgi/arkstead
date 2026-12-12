#!/usr/bin/env python3
"""
Write tags into ARCHIVE copies of music (never source files).

  retag.py preview <source>   show which archived files would get which tags
  retag.py run <source>       write them

Only files whose identity came from an ACCEPTED fingerprint match are tagged, and only
missing fields are filled (existing tags are never overwritten).  Each file is rewritten to a
temp file, the audio packets are checksummed before/after and must be identical, then the temp
file atomically replaces the archive copy.  The original content hash stays the file's identity
in `archive` (so duplicates on other drives are still recognised); the new hash is stored in
`retagged` and every change is written to the audit log.
"""
import datetime as dt, json, os, shutil, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tools  # noqa: E402  (where every outside program is found)
import archiver  # noqa: E402
import fingerprint  # noqa: E402

FFMPEG = tools.path("ffmpeg")
METAFLAC = tools.path("metaflac")
FIELDS = [  # (planner/exif key, ffmpeg key, vorbis key)
    ("Title", "title", "TITLE"), ("Artist", "artist", "ARTIST"), ("AlbumArtist", "album_artist", "ALBUMARTIST"),
    ("Album", "album", "ALBUM"), ("Track", "track", "TRACKNUMBER"), ("PartOfSet", "disc", "DISCNUMBER"),
    ("Year", "date", "DATE"),
]


def db():
    c = fingerprint.db()
    c.execute("CREATE TABLE IF NOT EXISTS retagged(dest TEXT PRIMARY KEY, orig_sha256 TEXT, new_sha256 TEXT, "
              "tags TEXT, ts TEXT)")
    return c


def audio_md5(path):
    """Checksum of the audio packets only (ignores tags/cover), via ffmpeg's md5 muxer."""
    p = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-map", "0:a", "-c", "copy", "-f", "md5", "-"],
                       capture_output=True, text=True)
    if p.returncode != 0 or not p.stdout.startswith("MD5="):
        raise RuntimeError("could not read audio stream: %s" % p.stderr.strip()[:200])
    return p.stdout.strip()


ID3_FRAMES = {"Title": "TIT2", "Artist": "TPE1", "AlbumArtist": "TPE2", "Album": "TALB", "Track": "TRCK", "PartOfSet": "TPOS", "Year": "TYER"}


def _codec(path):
    p = subprocess.run([FFMPEG.replace("ffmpeg", "ffprobe"), "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name",
                        "-of", "default=nw=1:nk=1", path], capture_output=True, text=True)
    return p.stdout.strip()


def _id3_raw(src, dst, tags, release_id=None):
    """An ID3v2.3 tag written in front of the audio by hand, for files ffmpeg's MP3 writer refuses (MPEG layer II
    audio named .mp3). Frames already in the old tag that we don't set are kept; the audio bytes are copied as they are."""
    data = open(src, "rb").read()
    old, body = [], data
    if data[:3] == b"ID3" and len(data) > 10:
        ver, size = data[3], sum((b & 0x7F) << (7 * (3 - i)) for i, b in enumerate(data[6:10]))
        body = data[10 + size:]
        if ver == 3 and not data[5] & 0x40:                 # keep v2.3 frames (no extended header) we won't replace
            i, tag = 10, data[10:10 + size]
            j = 0
            while j + 10 <= len(tag) and tag[j:j + 4].strip(b"\0"):
                fid, fsz = tag[j:j + 4].decode("latin-1"), int.from_bytes(tag[j + 4:j + 8], "big")
                old.append((fid, tag[j:j + 10 + fsz])); j += 10 + fsz
    mine = {ID3_FRAMES[k]: str(v) for k, v in tags.items() if k in ID3_FRAMES and str(v or "").strip()}
    frames = b"".join(raw for fid, raw in old if fid not in mine and not (release_id and fid == "TXXX"))
    for fid, v in mine.items():
        payload = b"\x01" + v.encode("utf-16")             # UTF-16 with BOM: any language
        frames += fid.encode() + len(payload).to_bytes(4, "big") + b"\0\0" + payload
    if release_id:
        payload = b"\x01" + "MusicBrainz Album Id".encode("utf-16") + b"\0\0" + release_id.encode("utf-16")
        frames += b"TXXX" + len(payload).to_bytes(4, "big") + b"\0\0" + payload
    n = len(frames) + 256                                  # a little padding for later edits
    head = b"ID3\x03\x00\x00" + bytes((n >> 21 & 0x7F, n >> 14 & 0x7F, n >> 7 & 0x7F, n & 0x7F))
    with open(dst, "wb") as f: f.write(head + frames + b"\0" * 256 + body)


def write_tags(path, tags, release_id=None):
    """Fill `tags` ({planner key: value}) into the file at `path` in place (atomically). Returns new sha256."""
    path = os.path.abspath(path)
    if not path.startswith(archiver.ARCHIVE + os.sep):
        raise RuntimeError("refusing to write outside the archive: %s" % path)
    ext = archiver.ext_of(path)
    before = audio_md5(path)
    tmp = os.path.join(os.path.dirname(path), ".retag-" + os.path.basename(path))
    try:
        if ext == "mp3" and _codec(path) == "mp2":
            _id3_raw(path, tmp, tags, release_id)
            p = subprocess.CompletedProcess([], 0, "", "")
        elif ext == "flac":
            shutil.copy2(path, tmp)
            args = [METAFLAC]
            for k, _, vk in FIELDS:
                if tags.get(k): args += ["--remove-tag=%s" % vk, "--set-tag=%s=%s" % (vk, tags[k])]     # replace, never add a 2nd value
            if release_id: args += ["--remove-tag=MUSICBRAINZ_ALBUMID", "--set-tag=MUSICBRAINZ_ALBUMID=%s" % release_id]
            args.append(tmp)
            p = subprocess.run(args, capture_output=True, text=True)
        else:
            def ff(extra):
                args = [FFMPEG, "-v", "error", "-y", "-i", path, "-map", "0", "-c", "copy", "-map_metadata", "0"]
                if ext == "mp3": args += ["-id3v2_version", "3"] + extra
                for k, fk, _ in FIELDS:
                    if tags.get(k): args += ["-metadata", "%s=%s" % (fk, tags[k])]
                if release_id: args += ["-metadata", "MusicBrainz Album Id=%s" % release_id]
                args += ["-f", {"m4a": "ipod", "aac": "adts", "ogg": "ogg", "opus": "ogg"}.get(ext, ext), tmp]
                return subprocess.run(args, capture_output=True, text=True)
            # MP3s: ffmpeg adds a Xing/Info header (shifts how a header-less file's first frames are read) and an ID3v1
            # tag (glued onto a cut-short last frame); fall back to leaving those out so the audio stays byte-for-byte the same
            tries = (["-write_id3v1", "1"], ["-write_id3v1", "1", "-write_xing", "0"], ["-write_xing", "0"]) if ext == "mp3" else ([],)
            for extra in tries:
                p = ff(extra)
                if p.returncode != 0 or audio_md5(tmp) == before: break
        if p.returncode != 0:
            raise RuntimeError("tag write failed: %s" % p.stderr.strip()[:200])
        if audio_md5(tmp) != before:
            raise RuntimeError("audio changed during tag write — discarded")
        shutil.copystat(path, tmp)
        os.replace(tmp, path)
        return archiver.sha256(path)
    finally:
        if os.path.exists(tmp): os.remove(tmp)


def todo(c, sid):
    """[(plan row, tags_to_fill, release_id)] for archived files covered by accepted fingerprint albums."""
    fpm = fingerprint.fp_meta(c, sid)
    rel_of = {}
    for a in c.execute("SELECT tracks, release_id FROM fp_albums WHERE source_id=? AND status='accepted'", (sid,)):
        for fid in json.loads(a["tracks"] or "{}"):
            rel_of[int(fid)] = a["release_id"]
    done = {r["dest"] for r in c.execute("SELECT dest FROM retagged")}
    out = []
    for r in c.execute("SELECT p.dest, p.file_id, f.meta, f.sha256 FROM plan p JOIN files f ON f.id=p.file_id "
                       "WHERE p.source_id=? AND p.status='done' AND p.category LIKE 'music-%' AND f.kind='audio'", (sid,)):
        if r["file_id"] not in fpm or r["dest"] in done:
            continue
        real = json.loads(r["meta"] or "{}")
        fill = {k: fpm[r["file_id"]].get(k) for k, _, _ in FIELDS
                if fpm[r["file_id"]].get(k) and not archiver.first(real, k)}
        if fill:
            out.append((r, fill, rel_of.get(r["file_id"])))
    return out


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ("preview", "run"):
        sys.exit(__doc__)
    cmd, name = sys.argv[1:]
    c = db(); sid = archiver.source_row(c, name)["id"]
    dvi = archiver.volume_info(archiver.ARCHIVE)
    items = todo(c, sid)
    print("%d archived files to tag" % len(items))
    ok = errs = 0
    for i, (r, fill, rel) in enumerate(items):
        path = os.path.join(archiver.ARCHIVE, r["dest"])
        if cmd == "preview":
            if i < 50: print("  %s\n    + %s" % (r["dest"], ", ".join("%s=%s" % kv for kv in fill.items())))
            continue
        try:
            new = write_tags(path, fill, rel)
            c.execute("INSERT OR REPLACE INTO retagged(dest, orig_sha256, new_sha256, tags, ts) VALUES(?,?,?,?,?)",
                      (r["dest"], r["sha256"], new, json.dumps(fill), dt.datetime.now().isoformat(timespec="seconds")))
            archiver.audit(c, "retagged", source=name, dest_abs=path, dest_volume=dvi.get("volume_name"),
                           dest_volume_uuid=dvi.get("volume_uuid"), dest_drive=archiver.drive_label(dvi),
                           sha256=new, error=None)
            ok += 1
        except Exception as e:
            errs += 1
            archiver.audit(c, "retag-failed", source=name, dest_abs=path, error=str(e)[:300])
            print("  FAILED %s: %s" % (path, e))
        if i % 20 == 0:
            c.commit(); archiver.status(name, "tagging", i + 1, len(items), r["dest"])
    c.commit()
    if cmd == "run":
        archiver.status(name, "tagged", ok, len(items), "%d errors" % errs)
    print("tagged %d, errors %d" % (ok, errs))


if __name__ == "__main__":
    main()
