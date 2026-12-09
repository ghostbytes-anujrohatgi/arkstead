"""Runs one plugin's server part in its own process (started by plugins.py, inside a macOS sandbox).

It talks to Arkstead over stdin/stdout, one JSON message per line:
  Arkstead -> here:  {"t": "call", "id", "method", "name", "arg"}   a request to /api/plugins/<id>/<name>
                     {"t": "event", "event", "data"}                 something happened in Arkstead
                     {"t": "answer", "id", "result" | "error"}       the answer to an ask
  here -> Arkstead:  {"t": "reply", "id", "result" | "error"}
                     {"t": "ask", "id", "fn", "args"}                 read something through Arkstead
                     {"t": "ready"}
The plugin never gets Arkstead's databases or paths into the archive: it asks, and Arkstead decides.
Only the standard library is used here, so the sandbox doesn't need to reach Arkstead's own code.
"""
import importlib.util, itertools, json, os, sys, threading, traceback

OUT = sys.stdout
sys.stdout = sys.stderr            # a plugin's print() goes to its log, never into the bridge
_lock, _pending, _ids = threading.Lock(), {}, itertools.count(1)


def send(m):
    with _lock:
        OUT.write(json.dumps(m, default=str) + "\n"); OUT.flush()


class ArksteadError(Exception):
    pass


def ask(fn, **args):
    i = next(_ids); ev = threading.Event(); _pending[i] = [ev, None]
    send({"t": "ask", "id": i, "fn": fn, "args": args})
    if not ev.wait(60): _pending.pop(i, None); raise ArksteadError("Arkstead didn't answer")
    r = _pending.pop(i)[1]
    if "error" in r: raise ArksteadError(r["error"])
    return r.get("result")


class API:
    """What register(api) gets. Every read goes through Arkstead, which checks the plugin's permissions."""

    def __init__(self, pid, own):
        self.id, self.own_dir = pid, own        # own_dir: the only folder this process can write to
        self.routes = {"GET": {}, "POST": {}}
        self.hooks = {}

    def get(self, name, fn): self.routes["GET"][name] = fn
    def post(self, name, fn): self.routes["POST"][name] = fn
    def on(self, event, fn): self.hooks.setdefault(event, []).append(fn)
    def log(self, msg): print(msg, flush=True)

    # reading (index:read)
    def search(self, query=None, offset=0, limit=100): return ask("search", query=query or {}, offset=offset, limit=limit)
    def track(self, path): return ask("track", path=path)
    def lyrics(self, path): return ask("lyrics", path=path)
    def lyric_songs(self, q="", limit=300): return ask("lyric_songs", q=q, limit=limit)
    # playing (play): a URL Arkstead streams the song from; never a file path
    def stream_url(self, path): return ask("stream_url", path=path)


def main():
    plugin_dir, pid, entry, own = sys.argv[1:5]
    api = API(pid, own)
    try:
        spec = importlib.util.spec_from_file_location("arkplugin_" + pid.replace("-", "_"), os.path.join(plugin_dir, entry))
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        if hasattr(mod, "register"): mod.register(api)
    except Exception:
        traceback.print_exc(); sys.stderr.flush()
        send({"t": "failed", "error": traceback.format_exc().strip().splitlines()[-1]})
        return
    send({"t": "ready"})

    def run_call(m):
        fn = api.routes.get(m.get("method"), {}).get(m.get("name"))
        if not fn: return send({"t": "reply", "id": m["id"], "error": "not found", "code": 404})
        try: send({"t": "reply", "id": m["id"], "result": fn(m.get("arg"))})
        except Exception as e:
            traceback.print_exc(); send({"t": "reply", "id": m["id"], "error": str(e) or type(e).__name__})

    def run_event(m):
        for fn in api.hooks.get(m.get("event"), []):
            try: fn(**(m.get("data") or {}))
            except Exception: traceback.print_exc()

    for line in sys.stdin:           # Arkstead closing the pipe ends the plugin
        try: m = json.loads(line)
        except ValueError: continue
        t = m.get("t")
        if t == "answer":
            p = _pending.get(m.get("id"))
            if p: p[1] = m; p[0].set()
        elif t == "call": threading.Thread(target=run_call, args=(m,), daemon=True).start()
        elif t == "event": threading.Thread(target=run_event, args=(m,), daemon=True).start()


if __name__ == "__main__":
    main()
