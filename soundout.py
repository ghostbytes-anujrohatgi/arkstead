"""Which output this Mac is playing through right now (its speakers, a USB box, AirPods, an AirPlay speaker…),
read from CoreAudio. Only read, never changed. Used to switch the player's sound profile automatically."""
import ctypes, ctypes.util, struct, sys, time

_cache = {"t": 0.0, "v": None}


def _fourcc(s): return struct.unpack(">I", s.encode())[0]


_KIND = {_fourcc("bltn"): "built-in", _fourcc("usb "): "USB", _fourcc("blue"): "Bluetooth", _fourcc("blea"): "Bluetooth",
         _fourcc("airp"): "AirPlay", _fourcc("hdmi"): "HDMI", _fourcc("dprt"): "DisplayPort", _fourcc("thun"): "Thunderbolt",
         _fourcc("fwir"): "FireWire", _fourcc("pci "): "PCI", _fourcc("virt"): "virtual", _fourcc("grup"): "aggregate", _fourcc("ntwk"): "network"}


class _Addr(ctypes.Structure):
    _fields_ = [("sel", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("elem", ctypes.c_uint32)]


def _read():
    ca = ctypes.CDLL(ctypes.util.find_library("CoreAudio"))
    cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
    get = ca.AudioObjectGetPropertyData
    get.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Addr), ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    glob, main = _fourcc("glob"), 0

    def u32(obj, sel, scope=glob):
        v, n = ctypes.c_uint32(0), ctypes.c_uint32(4)
        if get(obj, ctypes.byref(_Addr(sel, scope, main)), 0, None, ctypes.byref(n), ctypes.byref(v)): return None
        return v.value

    def text(obj, sel):
        ref, n = ctypes.c_void_p(), ctypes.c_uint32(ctypes.sizeof(ctypes.c_void_p))
        if get(obj, ctypes.byref(_Addr(sel, glob, main)), 0, None, ctypes.byref(n), ctypes.byref(ref)) or not ref.value: return ""
        buf = ctypes.create_string_buffer(512)
        ok = cf.CFStringGetCString(ref, buf, 512, 0x08000100)          # UTF-8
        cf.CFRelease(ref)
        return buf.value.decode("utf-8", "replace") if ok else ""

    dev = u32(1, _fourcc("dOut"))                     # kAudioObjectSystemObject, default output device
    if not dev: return None
    name, uid = text(dev, _fourcc("lnam")), text(dev, _fourcc("uid "))
    kind = _KIND.get(u32(dev, _fourcc("tran")) or 0, "other")
    return {"key": "mac:" + (uid or name), "name": name or "This Mac's output", "kind": kind}


def profile_for(key):
    """{"name", "settings"} of the player preset given to an output (player-eq.json), or None."""
    import json, os
    from paths import SYSTEM
    try:
        with open(os.path.join(SYSTEM, "player-eq.json")) as f: d = json.load(f)
    except (OSError, ValueError):
        return None
    n = ((d.get("outputs") or {}).get(key) or {}).get("preset")
    p = (d.get("presets") or {}).get(n) if n else None
    return {"name": n, "settings": p} if p else None


def current():
    """{"key", "name", "kind"} of the output this Mac uses now, or None (cached for 2 s)."""
    if sys.platform != "darwin": return None
    if time.time() - _cache["t"] > 2:
        try: _cache["v"] = _read()
        except Exception: _cache["v"] = None
        _cache["t"] = time.time()
    return _cache["v"]


if __name__ == "__main__":
    print(current())
