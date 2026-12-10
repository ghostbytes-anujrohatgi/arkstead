"""Arkstead's AirPlay helper. Runs with the Python in <data>/speakers-env, where pyatv (MIT) is installed,
so Arkstead's own server needs nothing extra. speakers.py starts it; nobody else should.

  python speakers_airplay.py scan [seconds]        one JSON line per AirPlay speaker found on the home network
  python speakers_airplay.py stream <id> [volume] [address]  play the sound arriving on stdin (WAV, FLAC or MP3) on that speaker;
                                                    with its address it is asked directly, which is much quicker than searching

  python speakers_airplay.py wait                 load pyatv now, say {"t": "ready"}, then read one JSON line
                                                    {"id", "volume", "address"} and stream the rest of stdin like "stream"
                                                    (Arkstead keeps one waiting so Send starts in about a second, not five)

While streaming it prints JSON lines: {"t": "connected"}, {"t": "playing"}, {"t": "done"} or {"t": "error", "msg": ...}.
Only AirPlay 1 (RAOP) is used: it reaches HomePods, Apple TVs, AirPort Express and most AirPlay speakers."""
import asyncio, json, sys


def say(**m):
    sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()


async def scan(secs):
    import pyatv
    from pyatv.const import Protocol
    loop = asyncio.get_running_loop()
    for conf in await pyatv.scan(loop, timeout=secs, protocol=Protocol.RAOP):
        svc = conf.get_service(Protocol.RAOP)
        if not svc: continue
        props = dict(svc.properties or {})
        say(t="speaker", id=conf.identifier, name=conf.name, address=str(conf.address),
            model=str(conf.device_info.model_str or ""), password=bool(svc.requires_password),
            pairing=str(svc.pairing.name if svc.pairing else ""), am=props.get("am", ""))


async def stream(ident, volume, address=None):
    import pyatv
    from pyatv.const import Protocol
    loop = asyncio.get_running_loop()
    found = await pyatv.scan(loop, identifier=ident, hosts=[address], timeout=3, protocol=Protocol.RAOP) if address else []
    if not found: found = await pyatv.scan(loop, identifier=ident, timeout=5, protocol=Protocol.RAOP)
    if not found: return say(t="error", msg="that speaker didn't answer on the network")
    atv = await pyatv.connect(found[0], loop, protocol=Protocol.RAOP)
    try:
        say(t="connected", name=found[0].name)
        if volume is not None:
            try: await atv.audio.set_volume(float(volume))
            except Exception as e: say(t="note", msg="couldn't set the volume: %s" % e)
        say(t="playing")
        await atv.stream.stream_file(sys.stdin.buffer)
        say(t="done")
    finally:
        atv.close()


def main():
    try:
        if len(sys.argv) >= 2 and sys.argv[1] == "scan":
            asyncio.run(scan(float(sys.argv[2]) if len(sys.argv) > 2 else 4))
        elif len(sys.argv) >= 2 and sys.argv[1] == "wait":
            import pyatv  # noqa: F401  (loading it is the slow part)
            say(t="ready")
            job = json.loads(sys.stdin.buffer.readline() or b"{}")
            if not job.get("id"): return
            asyncio.run(stream(str(job["id"]), job.get("volume"), job.get("address") or None))
        elif len(sys.argv) >= 3 and sys.argv[1] == "stream":
            vol = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] != "-" else None
            asyncio.run(stream(sys.argv[2], vol, sys.argv[4] if len(sys.argv) > 4 else None))
        else:
            say(t="error", msg="usage: scan [seconds] | stream <id> [volume]")
    except KeyboardInterrupt:
        pass
    except Exception as e:
        say(t="error", msg="%s: %s" % (type(e).__name__, e))


if __name__ == "__main__":
    main()
