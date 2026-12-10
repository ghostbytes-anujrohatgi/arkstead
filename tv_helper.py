"""Arkstead's TV helper: tells Apple TVs (AirPlay, pyatv) and Google Cast screens (pychromecast) to play a video URL
that Arkstead serves on the home network, and reads back where they are. It runs with the Python in
<data>/speakers-env, where pyatv (MIT) and pychromecast (MIT) are installed, so Arkstead's own server needs nothing
extra. tvcast.py starts one and keeps it; nobody else should.

It reads one JSON request per line on stdin and answers one JSON line per request on stdout:
  {"n": 1, "op": "scan", "secs": 4}                          -> {"n": 1, "screens": [{"kind", "id", "name", "model", "address"}]}
  {"n": 2, "op": "play", "kind", "id", "address", "url", "title"} -> {"n": 2, "ok": true}
  {"n": 3, "op": "control", "kind", "id", "do": "play|pause|seek|stop", "t": 12.5}
  {"n": 4, "op": "status", "kind", "id"}                    -> {"n": 4, "t": 12.3, "playing": true, "state": "..."}
  {"n": 5, "op": "pair", "kind": "airplay", "id", "address"(, "pin")} -> the TV shows a code; with "pin" -> {"creds": {...}}
Apple TV requests may carry "creds" from an earlier pairing (Arkstead keeps them in its data folder, never in the repo).
Errors come back as {"n": .., "error": "..."}. Discovery is mDNS on the local network only; nothing is sent anywhere else."""
import asyncio, json, sys, threading, time

_casts = {}          # cast uuid -> pychromecast.Chromecast (connected)
_atvs = {}           # apple tv identifier -> connected pyatv device
_browser = {"b": None, "seen": {}}


def say(m):
    sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()


# ---------------------------------------------------------------- Google Cast (pychromecast, its own threads)
def _cast_browser():
    if _browser["b"]: return _browser["b"]
    import pychromecast, zeroconf
    zc = zeroconf.Zeroconf()
    class L(pychromecast.discovery.AbstractCastListener):
        def add_cast(self, uuid, service): _browser["seen"][str(uuid)] = True
        def update_cast(self, uuid, service): pass
        def remove_cast(self, uuid, service, cast_info): _browser["seen"].pop(str(uuid), None)
    b = pychromecast.discovery.CastBrowser(L(), zc)
    b.start_discovery()
    _browser["b"] = b
    return b


def cast_scan(secs):
    b = _cast_browser()
    time.sleep(min(secs, 4))
    end = time.time() + 4                     # a device says whether it has a screen a moment after it's found
    while time.time() < end and any(i.cast_type is None for i in list(b.devices.values())): time.sleep(0.25)
    out = []
    for u, info in list(b.devices.items()):
        out.append({"kind": "cast", "id": str(u), "name": info.friendly_name, "model": info.model_name or "",
                    "address": str(info.host), "audio_only": None if info.cast_type is None else info.cast_type == "audio"})
    return out


def _cast(ident):
    c = _casts.get(ident)
    if c and c.socket_client.is_connected: return c
    import pychromecast
    b = _cast_browser()
    info = next((i for u, i in b.devices.items() if str(u) == ident), None)
    if not info:
        time.sleep(3); info = next((i for u, i in b.devices.items() if str(u) == ident), None)
    if not info: raise RuntimeError("that Cast screen didn't answer on the network")
    c = pychromecast.get_chromecast_from_cast_info(info, b.zc)
    c.wait(timeout=10)
    _casts[ident] = c
    return c


def cast_play(ident, url, title, mime):
    c = _cast(ident)
    mc = c.media_controller
    mc.play_media(url, mime or "application/x-mpegURL", title=title or "Karaoke", stream_type="BUFFERED")
    mc.block_until_active(timeout=15)
    return {"ok": True}


def cast_control(ident, do, t):
    mc = _cast(ident).media_controller
    if do == "play": mc.play()
    elif do == "pause": mc.pause()
    elif do == "seek": mc.seek(float(t or 0))
    elif do == "stop":
        try: mc.stop()
        finally: _casts.pop(ident, None)
    else: raise ValueError("play, pause, seek or stop")
    return {"ok": True}


def cast_status(ident):
    c = _cast(ident); s = c.media_controller.status
    try: c.media_controller.update_status()
    except Exception: pass
    st = (s.player_state or "").upper()
    return {"t": float(s.adjusted_current_time or s.current_time or 0), "playing": st == "PLAYING", "state": st.lower() or "idle",
            "buffering": st == "BUFFERING"}


# ---------------------------------------------------------------- Apple TV (pyatv, asyncio)
async def atv_scan(loop, secs):
    import pyatv
    from pyatv.const import Protocol
    out = []
    for conf in await pyatv.scan(loop, timeout=secs, protocol=Protocol.AirPlay):
        svc = conf.get_service(Protocol.AirPlay)
        if not svc: continue
        model = str(conf.device_info.model_str or "")
        f = [int(x, 16) for x in str((svc.properties or {}).get("features", "0")).split(",") if x.strip()]
        if not (f and f[0] & 1): continue          # bit 0 of AirPlay's feature flags: it can show video (speakers can't)
        out.append({"kind": "airplay", "id": conf.identifier, "name": conf.name, "model": model, "address": str(conf.address),
                    "pairing": str(svc.pairing.name if svc.pairing else ""), "password": bool(svc.requires_password)})
    return out


async def _find(loop, ident, address=None):
    import pyatv
    found = await pyatv.scan(loop, identifier=ident, hosts=[address], timeout=3) if address else []
    if not found: found = await pyatv.scan(loop, identifier=ident, timeout=5)
    if not found: raise RuntimeError("that Apple TV didn't answer on the network")
    return found[0]


async def _atv(loop, ident, address=None, creds=None):
    a = _atvs.get(ident)
    if a: return a
    import pyatv
    from pyatv.const import Protocol
    conf = await _find(loop, ident, address)
    for proto, c in (creds or {}).items():
        try: conf.set_credentials(Protocol[proto], c)
        except Exception: pass
    svc = conf.get_service(Protocol.AirPlay)
    if svc and svc.pairing and svc.pairing.name == "Mandatory" and not (creds or {}).get("AirPlay"):
        raise RuntimeError("PAIR: this Apple TV wants to be paired with Arkstead first (it shows a 4-digit code)")
    a = await pyatv.connect(conf, loop)
    _atvs[ident] = a
    return a


_pairing = {}


async def atv_pair(loop, ident, address, pin=None):
    """Pair with an Apple TV's AirPlay: first call shows a code on the TV, the second (with that code) finishes."""
    import pyatv
    from pyatv.const import Protocol
    if pin is None:
        old = _pairing.pop(ident, None)
        if old: await old.close()
        conf = await _find(loop, ident, address)
        h = await pyatv.pair(conf, Protocol.AirPlay, loop)
        await h.begin()
        _pairing[ident] = h
        return {"ok": True, "needs_pin": h.device_provides_pin}
    h = _pairing.pop(ident, None)
    if not h: raise RuntimeError("start pairing again")
    try:
        h.pin(int(str(pin).strip()))
        await h.finish()
        if not h.has_paired: raise RuntimeError("that code wasn't right")
        return {"ok": True, "creds": {"AirPlay": h.service.credentials}}
    finally:
        await h.close()


async def atv_play(loop, ident, address, url, creds):
    a = await _atv(loop, ident, address, creds)
    # play_url returns once the Apple TV has the URL; it keeps playing on its own after that
    task = asyncio.ensure_future(a.stream.play_url(url))
    for _ in range(40):
        await asyncio.sleep(0.25)
        if task.done():
            task.result(); break
    return {"ok": True}


async def atv_control(loop, ident, do, t, creds):
    a = await _atv(loop, ident, None, creds)
    rc = a.remote_control
    if do == "play": await rc.play()
    elif do == "pause": await rc.pause()
    elif do == "seek": await rc.set_position(int(float(t or 0)))
    elif do == "stop":
        try: await rc.stop()
        finally:
            _atvs.pop(ident, None); a.close()
    else: raise ValueError("play, pause, seek or stop")
    return {"ok": True}


async def atv_status(loop, ident, creds):
    a = await _atv(loop, ident, None, creds)
    p = await a.metadata.playing()
    st = str(p.device_state.name if p.device_state else "").lower()
    return {"t": float(p.position or 0), "playing": st == "playing", "state": st or "idle", "buffering": st == "loading"}


# ---------------------------------------------------------------- the request loop
async def handle(loop, r):
    op, kind = r.get("op"), r.get("kind")
    run = lambda f, *a: loop.run_in_executor(None, f, *a)
    if op == "scan":
        secs = float(r.get("secs") or 4)
        got = await asyncio.gather(atv_scan(loop, secs), run(cast_scan, secs), return_exceptions=True)
        screens, notes = [], []
        for part, g in zip(("airplay", "cast"), got):        # notes say which part and what kind of trouble; Arkstead words them
            if isinstance(g, Exception): notes.append({"part": part, "type": type(g).__name__, "msg": str(g)[:200]})
            else: screens += g
        return {"screens": screens, "notes": notes}
    if kind == "cast":
        if op == "play": return await run(cast_play, r["id"], r["url"], r.get("title"), r.get("mime"))
        if op == "control": return await run(cast_control, r["id"], r.get("do"), r.get("t"))
        if op == "status": return await run(cast_status, r["id"])
    if kind == "airplay":
        cr = r.get("creds") or {}
        if op == "play": return await atv_play(loop, r["id"], r.get("address"), r["url"], cr)
        if op == "control": return await atv_control(loop, r["id"], r.get("do"), r.get("t"), cr)
        if op == "status": return await atv_status(loop, r["id"], cr)
        if op == "pair": return await atv_pair(loop, r["id"], r.get("address"), r.get("pin"))
    raise ValueError("unknown request")


async def main():
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    say({"t": "ready"})
    while True:
        line = await reader.readline()
        if not line: break
        try: r = json.loads(line)
        except ValueError: continue
        async def one(r=r):
            try: say(dict(await asyncio.wait_for(handle(loop, r), 30), n=r.get("n")))
            except Exception as e: say({"n": r.get("n"), "error": "%s: %s" % (type(e).__name__, e) if not isinstance(e, RuntimeError) else str(e)})
        asyncio.ensure_future(one())
    for a in _atvs.values():
        try: a.close()
        except Exception: pass


if __name__ == "__main__":
    try: asyncio.run(main())
    except KeyboardInterrupt: pass
