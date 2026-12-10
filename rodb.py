"""Shared read-only connections to Arkstead's own databases, each with a large page cache.

The databases live in the data folder, which is usually on the archive drive (a USB disk). A fresh connection
per question starts with an empty cache, and on a Mac short of memory the system's file cache drops those pages
within a minute, so each question re-read the disk: 2-4 s for a query that takes 0.01 s from memory.

One long-lived connection per database keeps its pages in Arkstead's memory. SQLite checks on every read whether
another program (the disc station, a copy job) changed the file, and drops its cache when it did, so answers are
never stale. Reads only: writes keep using their own connections."""
import sqlite3, threading

_conns = {}
_guard = threading.Lock()
CACHE_KB = 65536          # up to 64 MB of pages per database; the catalog is about 25 MB


def _conn(path, timeout):
    with _guard:
        x = _conns.get(path)
        if x is None:
            c = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=timeout, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA cache_size=-%d" % CACHE_KB)
            x = _conns[path] = (c, threading.Lock())
        return x


def rows(path, sql, params=(), timeout=15):
    """Every row of a read-only query, as dicts. One question at a time per database."""
    c, lock = _conn(path, timeout)
    with lock:
        try:
            return [dict(r) for r in c.execute(sql, params)]
        except sqlite3.DatabaseError:
            forget(path)                 # the file was replaced (a restore) or is damaged: start again next time
            raise


def tuples(path, sql, params=(), timeout=15):
    """Like rows(), as plain tuples (for code that unpacks rows by position)."""
    c, lock = _conn(path, timeout)
    with lock:
        try:
            return [tuple(r) for r in c.execute(sql, params)]
        except sqlite3.DatabaseError:
            forget(path)
            raise


def forget(path=None):
    """Close the shared connection(s): after the data folder moves or a database is restored."""
    with _guard:
        for p in ([path] if path else list(_conns)):
            x = _conns.pop(p, None)
            if x:
                try: x[0].close()
                except Exception: pass
