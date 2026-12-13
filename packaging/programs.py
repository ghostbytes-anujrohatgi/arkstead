"""The outside programs that go inside a bundle (app/bin), with their licences (app/licenses).

Every download is pinned to one version and checked against its SHA-256. Prebuilt where the project (or a well-known
open-source build) publishes one; built here from the release source where it doesn't:

  everywhere   ffmpeg, ffprobe (ffmpeg-static 6.1.1), fpcalc (Chromaprint 1.6.2), flac + metaflac (1.5.0), exiftool (13.68)
  macOS        cd-paranoia (libcdio 2.4.0 + paranoia 2.0.2), ddrescue (1.30), dvdbackup (0.4.2 on libdvdread 6.1.3)

Reading discs needs macOS for now, so the disc programs are only built there. libdvdcss (for encrypted DVDs) is never
bundled: dvdbackup uses it when it's installed on the computer.

Building from source needs a C compiler and make; on macOS also pkg-config and lzip (`brew install pkgconf lzip`).
"""
import gzip, hashlib, os, shutil, subprocess, sys, tarfile, urllib.request, zipfile

FF = "https://github.com/eugeneware/ffmpeg-static/releases/download/b6.1.1/"
CP = "https://github.com/acoustid/chromaprint/releases/download/v1.6.2/"
SF = "https://sourceforge.net/projects/exiftool/files/"
D = {   # name: (url, sha256)
    "ffmpeg-darwin-arm64.gz": (FF + "ffmpeg-darwin-arm64.gz", "8923876afa8db5585022d7860ec7e589af192f441c56793971276d450ed3bbfa"),
    "ffmpeg-darwin-x64.gz": (FF + "ffmpeg-darwin-x64.gz", "929b375c1182d956c51f7ac25e0b2b0411fb01f6f407aa15c9758efeb4242106"),
    "ffmpeg-linux-arm64.gz": (FF + "ffmpeg-linux-arm64.gz", "754a678672298bc68156adff58aa7385a592c2b30b1d0ae8750c45c915c4bac0"),
    "ffmpeg-linux-x64.gz": (FF + "ffmpeg-linux-x64.gz", "bfe8a8fc511530457b528c48d77b5737527b504a3797a9bc4866aeca69c2dffa"),
    "ffmpeg-win32-x64.gz": (FF + "ffmpeg-win32-x64.gz", "8883a3dffbd0a16cf4ef95206ea05283f78908dbfb118f73c83f4951dcc06d77"),
    "ffprobe-darwin-arm64.gz": (FF + "ffprobe-darwin-arm64.gz", "d986a8ec7b030899fe66a8a288ed809a3543338705a3ce178cfb85869c5d80be"),
    "ffprobe-darwin-x64.gz": (FF + "ffprobe-darwin-x64.gz", "d4da574d6e2e197bd259b47d69cf262df9e312af24ad960444f6d806d3d4c186"),
    "ffprobe-linux-arm64.gz": (FF + "ffprobe-linux-arm64.gz", "2ab6aba60ee84412dff9188720703376cb4e7aaf7e0b5e43aa8249f2acae5bf8"),
    "ffprobe-linux-x64.gz": (FF + "ffprobe-linux-x64.gz", "25d9b6ccb05e3d9de9e04e31e2506d8dd7f9f0418981965ac6df12e8d3afd067"),
    "ffprobe-win32-x64.gz": (FF + "ffprobe-win32-x64.gz", "f309e6223ad89d2fe54bccd420a7709b66fd27540674e92309578ed491a43c8d"),
    "darwin-arm64.LICENSE": (FF + "darwin-arm64.LICENSE", "cb48bf09a11f5fb576cddb0431c8f5ed0a60157a9ec942adffc13907cbe083f2"),
    "darwin-arm64.README": (FF + "darwin-arm64.README", "05ba4b92c96605434b1aaae3eedf5a2c280c9607bf78ffca9a5b536d9af2dc6a"),
    "darwin-x64.LICENSE": (FF + "darwin-x64.LICENSE", "2e1d16c72fd74e12063776371da757322f8b77589386532f4fd8634bde7de1af"),
    "darwin-x64.README": (FF + "darwin-x64.README", "e88a0325f8e5b75210355e37341824f074d3cd82def2125be54c914b62848a36"),
    "linux-arm64.LICENSE": (FF + "linux-arm64.LICENSE", "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903"),
    "linux-arm64.README": (FF + "linux-arm64.README", "d6777d2fd276b23f0ac6666fa619e88ffe4826521881c7ff83836e30cb4acec2"),
    "linux-x64.LICENSE": (FF + "linux-x64.LICENSE", "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903"),
    "linux-x64.README": (FF + "linux-x64.README", "72f4b1b06d419d22ace6e7cc75f06826f90737345aa0b1736158929f4aacc537"),
    "win32-x64.LICENSE": (FF + "win32-x64.LICENSE", "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903"),
    "win32-x64.README": (FF + "win32-x64.README", "a636a7183c58006351acbaf35303c0ed85c6e1320fd4e80de453ba6157de6311"),
    "chromaprint-1.6.2.tar.gz": (CP + "chromaprint-1.6.2.tar.gz", "d54ada62c16b2db396d3251ec54fc7a58909c163131a1cfcf7fa6407dbc14360"),
    "fpcalc-linux-arm64.tar.gz": (CP + "chromaprint-fpcalc-1.6.2-linux-arm64.tar.gz", "3aa1498126ed272d805bc9d081c77965c9e1e1a0891bb112c13b56ef2ad47bad"),
    "fpcalc-linux-x64.tar.gz": (CP + "chromaprint-fpcalc-1.6.2-linux-x86_64.tar.gz", "c968ad4a0821592a79b158fb2e1f46cbe0a22a0a1dbc0743c67d68e75d15d2bb"),
    "fpcalc-macos-arm64.tar.gz": (CP + "chromaprint-fpcalc-1.6.2-macos-arm64.tar.gz", "f3bc56cb42d89a01237bb3f3629329e4ec75f7c1b0217acf6e9bf952ac47979b"),
    "fpcalc-macos-x64.tar.gz": (CP + "chromaprint-fpcalc-1.6.2-macos-x86_64.tar.gz", "5f7b21964163e9e1719ca76d89e71873e2bdba87e9c01d1bcb06da67132da2bb"),
    "fpcalc-windows-x64.zip": (CP + "chromaprint-fpcalc-1.6.2-windows-x86_64.zip", "b74369726676670af3ab0eadff45f960cf969fdf4a87a971ba37eaf8d530e874"),
    "flac-1.5.0-win.zip": ("https://github.com/xiph/flac/releases/download/1.5.0/flac-1.5.0-win.zip", "53f1500f0d6e7c61379d7fee50d4a9f7f504c650009506d9ba015530d76c0dde"),
    "flac-1.5.0.tar.xz": ("https://github.com/xiph/flac/releases/download/1.5.0/flac-1.5.0.tar.xz", "f2c1c76592a82ffff8413ba3c4a1299b6c7ab06c734dee03fd88630485c2b920"),
    "Image-ExifTool-13.68.tar.gz": (SF + "Image-ExifTool-13.68.tar.gz/download", "5924f8d1c12f1ac2327eaa0fc59516506d3ae14fdaf5e691b025a0946c2453ef"),
    "exiftool-13.68_64.zip": (SF + "exiftool-13.68_64.zip/download", "5a8826d52ecbf52147ad97326b00b35e00168b83fa068931f11be3984295b7bf"),
    "libcdio-2.4.0.tar.gz": ("https://github.com/libcdio/libcdio/releases/download/2.4.0/libcdio-2.4.0.tar.gz", "bf7cde63762bb12db7755c395c441e49406fde7e1d9f9a9be7e3b940b1f405d7"),
    "libcdio-paranoia-10.2+2.0.2.tar.gz": ("https://github.com/libcdio/libcdio-paranoia/releases/download/release-10.2%2B2.0.2/libcdio-paranoia-10.2+2.0.2.tar.gz",
                                           "99488b8b678f497cb2e2f4a1a9ab4a6329c7e2537a366d5e4fef47df52907ff6"),
    "ddrescue-1.30.tar.lz": ("https://ftp.gnu.org/gnu/ddrescue/ddrescue-1.30.tar.lz", "2264622d309d6c87a1cfc19148292b8859a688e9bc02d4702f5cd4f288745542"),
    "libdvdread-6.1.3.tar.bz2": ("https://download.videolan.org/pub/videolan/libdvdread/6.1.3/libdvdread-6.1.3.tar.bz2", "ce35454997a208cbe50e91232f0e73fb1ac3471965813a13b8730a8f18a15369"),
    "dvdbackup-0.4.2.tar.gz": ("https://downloads.sourceforge.net/project/dvdbackup/dvdbackup/dvdbackup-0.4.2/dvdbackup-0.4.2.tar.gz", "0a37c31cc6f2d3c146ec57064bda8a06cf5f2ec90455366cb250506bab964550"),
    "dvdbackup-compat.patch": ("https://raw.githubusercontent.com/Homebrew/homebrew-core/1cf441a09f572566b1b7c4695a4d169d1177248a/Patches/dvdbackup/compat.patch",
                               "12d54bc08b0eb2acf6429c256373d1d98ba3f6f14821c2bebbbb571eb7b9d82b"),
}
# The sources of what's built here, attached to each release beside the bundles.
SOURCES = ["flac-1.5.0.tar.xz", "libcdio-2.4.0.tar.gz", "libcdio-paranoia-10.2+2.0.2.tar.gz", "ddrescue-1.30.tar.lz",
           "libdvdread-6.1.3.tar.bz2", "dvdbackup-0.4.2.tar.gz", "dvdbackup-compat.patch", "chromaprint-1.6.2.tar.gz",
           "Image-ExifTool-13.68.tar.gz"]
FFNAME = {"macos-arm64": "darwin-arm64", "macos-x64": "darwin-x64", "linux-x64": "linux-x64", "linux-arm64": "linux-arm64", "windows-x64": "win32-x64"}
NOTICE = [  # program, version, licence, where its source is
    ("ffmpeg, ffprobe", "6.x (ffmpeg-static b6.1.1; ffmpeg-build-README.txt names the exact build)", "GPL-3.0-or-later", "https://ffmpeg.org/releases/ · build: https://github.com/eugeneware/ffmpeg-static"),
    ("fpcalc", "Chromaprint 1.6.2", "LGPL-2.1 (fpcalc built with FFmpeg)", CP + "chromaprint-1.6.2.tar.gz"),
    ("flac, metaflac", "1.5.0", "GPL-2.0-or-later (tools), BSD-3 (libFLAC)", D["flac-1.5.0.tar.xz"][0]),
    ("exiftool", "13.68", "Perl licence (Artistic or GPL-1.0-or-later)", D["Image-ExifTool-13.68.tar.gz"][0]),
    ("cd-paranoia", "libcdio 2.4.0, libcdio-paranoia 10.2+2.0.2", "GPL-3.0-or-later", D["libcdio-paranoia-10.2+2.0.2.tar.gz"][0] + " · " + D["libcdio-2.4.0.tar.gz"][0]),
    ("ddrescue", "1.30", "GPL-2.0-or-later", D["ddrescue-1.30.tar.lz"][0]),
    ("dvdbackup", "0.4.2 on libdvdread 6.1.3", "GPL-3.0-or-later / GPL-2.0-or-later", D["dvdbackup-0.4.2.tar.gz"][0] + " · " + D["libdvdread-6.1.3.tar.bz2"][0]),
]


def fetch(name, cache):
    url, want = D[name]
    dest = os.path.join(cache, name)
    if not os.path.exists(dest):
        print("downloading", name, flush=True)
        req = urllib.request.Request(url, headers={"User-Agent": "arkstead-build"})
        with urllib.request.urlopen(req, timeout=600) as r, open(dest + ".part", "wb") as f: shutil.copyfileobj(r, f)
        os.replace(dest + ".part", dest)
    h = hashlib.sha256()
    with open(dest, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    if h.hexdigest() != want:
        os.remove(dest); sys.exit("checksum mismatch for %s (download deleted; try again)" % name)
    return dest


def _x(path):
    os.chmod(path, 0o755)


def _gunzip(src, dst):
    with gzip.open(src) as i, open(dst, "wb") as o: shutil.copyfileobj(i, o)
    _x(dst)


def _member(arc, endswith, dst):
    """Copy the one file whose name ends with `endswith` out of a .tar.gz or .zip."""
    if arc.endswith(".zip"):
        with zipfile.ZipFile(arc) as z:
            n = next(n for n in z.namelist() if n.endswith(endswith))
            with z.open(n) as i, open(dst, "wb") as o: shutil.copyfileobj(i, o)
    else:
        with tarfile.open(arc) as t:
            m = next(m for m in t.getmembers() if m.name.endswith(endswith))
            with t.extractfile(m) as i, open(dst, "wb") as o: shutil.copyfileobj(i, o)
    _x(dst)


def _unpack(arc, into):
    os.makedirs(into, exist_ok=True)
    if arc.endswith(".tar.lz"):
        subprocess.run(["sh", "-c", 'lzip -dc "$0" | tar -x -C "$1"', arc, into], check=True)
    elif arc.endswith(".zip"):
        with zipfile.ZipFile(arc) as z: z.extractall(into)
    else:
        with tarfile.open(arc) as t: t.extractall(into, filter="data")
    names = [n for n in os.listdir(into) if not n.startswith(".")]
    return os.path.join(into, names[0]) if len(names) == 1 else into


# ---------------------------------------------------------------- building from source (macOS, Linux)
def _env(target, prefix):
    e = dict(os.environ)
    if target.startswith("macos"):
        arch = "arm64" if target.endswith("arm64") else "x86_64"
        e.update(MACOSX_DEPLOYMENT_TARGET="12.0", CC="clang -arch %s" % arch, CXX="clang++ -arch %s" % arch)
    e["CPPFLAGS"] = "-I%s/include" % prefix
    e["LDFLAGS"] = "-L%s/lib" % prefix
    e["PKG_CONFIG_PATH"] = os.path.join(prefix, "lib", "pkgconfig")
    return e


def _host(target):
    if target == "macos-x64": return ["--host=x86_64-apple-darwin"]
    if target == "macos-arm64": return ["--host=aarch64-apple-darwin"]
    return []


def _build(src, target, prefix, args, cwd=None):
    env = _env(target, prefix)
    jobs = str(os.cpu_count() or 2)
    run = lambda c: subprocess.run(c, cwd=cwd or src, env=env, check=True, stdout=subprocess.DEVNULL if "-q" in sys.argv else None)
    run(["./configure", "--prefix=" + prefix, "--disable-dependency-tracking"] + _host(target) + args)
    run(["make", "-j", jobs])
    run(["make", "install"])


def build_flac(target, cache, work, prefix):
    src = _unpack(fetch("flac-1.5.0.tar.xz", cache), os.path.join(work, "flac"))
    _build(src, target, prefix, ["--disable-shared", "--enable-static", "--disable-ogg", "--disable-doxygen-docs",
                                 "--disable-xmms-plugin", "--disable-cpplibs", "--disable-examples", "--disable-rpath"])
    return src, ["flac", "metaflac"], ["COPYING.GPL", "COPYING.Xiph"]


def build_cdparanoia(target, cache, work, prefix):
    cdio = _unpack(fetch("libcdio-2.4.0.tar.gz", cache), os.path.join(work, "libcdio"))
    _build(cdio, target, prefix, ["--disable-shared", "--enable-static", "--disable-cxx", "--disable-example-progs", "--without-cd-drive",
                                  "--without-cd-info", "--without-cdda-player", "--without-cd-read", "--without-iso-info",
                                  "--without-iso-read", "--disable-cddb", "--disable-vcd-info"])
    par = _unpack(fetch("libcdio-paranoia-10.2+2.0.2.tar.gz", cache), os.path.join(work, "paranoia"))
    _build(par, target, prefix, ["--disable-shared", "--enable-static", "--disable-cxx", "--disable-example-progs"])
    shutil.copy2(os.path.join(cdio, "COPYING"), os.path.join(prefix, "libcdio-COPYING"))
    return par, ["cd-paranoia"], ["COPYING", "../../prefix/libcdio-COPYING"]


def build_ddrescue(target, cache, work, prefix):
    src = _unpack(fetch("ddrescue-1.30.tar.lz", cache), os.path.join(work, "ddrescue"))
    env = _env(target, prefix)
    # ddrescue's configure is its own (not autoconf): it takes CXX/CXXFLAGS as arguments
    args = ["./configure", "--prefix=" + prefix, "CXX=" + env.get("CXX", "c++"), "CXXFLAGS=-O2"]
    subprocess.run(args, cwd=src, env=env, check=True)
    subprocess.run(["make", "-j", str(os.cpu_count() or 2)], cwd=src, env=env, check=True)
    shutil.copy2(os.path.join(src, "ddrescue"), os.path.join(prefix, "bin", "ddrescue"))
    return src, ["ddrescue"], ["COPYING"]


def build_dvdbackup(target, cache, work, prefix):
    dvdr = _unpack(fetch("libdvdread-6.1.3.tar.bz2", cache), os.path.join(work, "libdvdread"))
    _build(dvdr, target, prefix, ["--disable-shared", "--enable-static", "--disable-apidoc"])
    shutil.copy2(os.path.join(dvdr, "COPYING"), os.path.join(prefix, "libdvdread-COPYING"))
    src = _unpack(fetch("dvdbackup-0.4.2.tar.gz", cache), os.path.join(work, "dvdbackup"))
    subprocess.run(["patch", "-p1", "-i", fetch("dvdbackup-compat.patch", cache)], cwd=src, check=True)
    # cross-building, autoconf can't run a test program and assumes malloc(0) is broken (then rpl_malloc is missing)
    _build(src, target, prefix, ["ac_cv_func_malloc_0_nonnull=yes", "ac_cv_func_realloc_0_nonnull=yes"])
    return src, ["dvdbackup"], ["COPYING", "../../prefix/libdvdread-COPYING"]


# ---------------------------------------------------------------- one target
def install(target, bindir, licdir, cache, work):
    os.makedirs(bindir, exist_ok=True); os.makedirs(licdir, exist_ok=True); os.makedirs(cache, exist_ok=True)
    win = target.startswith("windows")
    exe = ".exe" if win else ""
    ff = FFNAME[target]
    for p in ("ffmpeg", "ffprobe"):
        _gunzip(fetch("%s-%s.gz" % (p, ff), cache), os.path.join(bindir, p + exe))
    shutil.copy2(fetch(ff + ".LICENSE", cache), os.path.join(licdir, "ffmpeg-LICENSE.txt"))
    shutil.copy2(fetch(ff + ".README", cache), os.path.join(licdir, "ffmpeg-build-README.txt"))

    fp = {"windows-x64": "fpcalc-windows-x64.zip"}.get(target, "fpcalc-%s.tar.gz" % target)
    _member(fetch(fp, cache), "fpcalc" + exe, os.path.join(bindir, "fpcalc" + exe))
    _member(fetch("chromaprint-1.6.2.tar.gz", cache), "/LICENSE.md", os.path.join(licdir, "fpcalc-chromaprint-LICENSE.txt"))

    if win:
        with zipfile.ZipFile(fetch("flac-1.5.0-win.zip", cache)) as z:
            for n in z.namelist():
                if "/Win64/" in n and not n.endswith("/"):
                    with z.open(n) as i, open(os.path.join(bindir, os.path.basename(n)), "wb") as o: shutil.copyfileobj(i, o)
                if n.endswith("COPYING.Xiph") or n.endswith("COPYING.GPL"):
                    with z.open(n) as i, open(os.path.join(licdir, "flac-" + os.path.basename(n) + ".txt"), "wb") as o: shutil.copyfileobj(i, o)
        et = _unpack(fetch("exiftool-13.68_64.zip", cache), os.path.join(work, "exiftool-win"))
        shutil.copy2(os.path.join(et, "exiftool(-k).exe"), os.path.join(bindir, "exiftool.exe"))
        shutil.copytree(os.path.join(et, "exiftool_files"), os.path.join(bindir, "exiftool_files"), dirs_exist_ok=True)
        shutil.copy2(os.path.join(et, "exiftool_files", "LICENSE"), os.path.join(licdir, "exiftool-perl-LICENSE.txt"))
    else:
        et = _unpack(fetch("Image-ExifTool-13.68.tar.gz", cache), os.path.join(work, "exiftool"))
        shutil.copy2(os.path.join(et, "exiftool"), os.path.join(bindir, "exiftool")); _x(os.path.join(bindir, "exiftool"))
        shutil.copytree(os.path.join(et, "lib"), os.path.join(bindir, "lib"), dirs_exist_ok=True)   # exiftool looks in lib/ beside itself
        shutil.copy2(os.path.join(et, "README"), os.path.join(licdir, "exiftool-README.txt"))     # its licence is stated there
        prefix = os.path.join(work, "prefix")
        os.makedirs(os.path.join(prefix, "bin"), exist_ok=True)
        builds = [("flac", build_flac)]
        if target.startswith("macos"):
            builds += [("cd-paranoia", build_cdparanoia), ("ddrescue", build_ddrescue), ("dvdbackup", build_dvdbackup)]
        for name, fn in builds:
            print("building", name, flush=True)
            src, progs, lics = fn(target, cache, work, prefix)
            for p in progs:
                shutil.copy2(os.path.join(prefix, "bin", p), os.path.join(bindir, p)); _x(os.path.join(bindir, p))
            for l in lics:
                if os.path.exists(os.path.join(src, l)): shutil.copy2(os.path.join(src, l), os.path.join(licdir, "%s-%s.txt" % (name, os.path.basename(l))))

    with open(os.path.join(licdir, "THIRD-PARTY.md"), "w") as f:
        f.write("# Programs inside this bundle\n\nEach is a separate open-source program that Arkstead runs; none is changed "
                "(dvdbackup carries Homebrew's small libdvdread compatibility patch). Licence texts are in this folder.\n\n"
                "| Program | Version | Licence | Source |\n| --- | --- | --- | --- |\n")
        for row in NOTICE:
            if not target.startswith("macos") and row[0] in ("cd-paranoia", "ddrescue", "dvdbackup"): continue
            f.write("| %s | %s | %s | %s |\n" % row)


def sources(cache, dest):
    """One .tar with the source of every program built here (for the release)."""
    with tarfile.open(dest, "w") as t:
        for n in SOURCES: t.add(fetch(n, cache), arcname="arkstead-program-sources/" + n)
    return dest


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True, choices=sorted(FFNAME))
    ap.add_argument("--out", required=True)
    ap.add_argument("--cache", default="dist/cache")
    a = ap.parse_args()
    install(a.target, os.path.join(a.out, "bin"), os.path.join(a.out, "licenses"), a.cache, os.path.join(a.out, "_work"))
