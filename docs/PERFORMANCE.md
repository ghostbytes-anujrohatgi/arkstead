# Arkstead speed check — 2026-12-09 (one user, page by page)

Measured on a real archive whose drive is a USB spinning disk, on a Mac with 8 GB of memory and little free.
The speed test page (`/perf`) opened every page in every place, an album, started a song (muted), searched and
scrolled Songs. Only reads; nothing in the archive changed.

| | Before | After |
|---|---|---|
| All 44 pages and actions, total time until settled | 101.6 s | 15.7 s |
| Pages over 3 s | 11 | 0 (plus the scroll test, which needs the window on screen) |
| Opening Arkstead | 9.8 s | 0.8 s warm, 2.3 s right after an update |
| Audit log / Settings / Albums / Recently added | 10.4 / 6.9 / 5.4 / 5.2 s | 0.1 / 0.2 / 0.3 / 0.0 s |

What was slow and the fix (#157, #158, #159):
1. **Our own databases re-read from the disk.** A fresh connection per request starts with an empty cache, and the
   system dropped the data folder's pages within a minute: 2–4 s per query instead of 0.01 s. `rodb.py` keeps one
   read connection per database with a 64 MB page cache; SQLite drops it whenever another program writes.
2. **Polled answers were rebuilt on nearly every poll** (kept 1.5–4 s, took 1–8 s to build). `cached()` now answers
   with the last result and rebuilds in the background; the overview's counts are re-read only when the catalog changes.
3. **The audit log loaded itself whole** (its self-pressing Load more sat under a scroll box). Fixed.
4. **Settings walked the whole data folder** on every open. Sizes are kept 5 minutes.
5. **After a restart** the warm-up now fills the page caches first; the index pass and preview maker wait 90–120 s.

How to measure:
- `/perf` — run the speed test; runs are saved in `<data folder>/perf/<date-time>.json` and compared with the last.
- Every GET answer carries `Server-Timing: app;dur=…, cpu;dur=…` (the gap between the two is waiting).
- `GET /api/perf-stats?seconds=600` — per-endpoint median / 95th / slowest. `GET /api/perf-profile?seconds=5` —
  where the server's threads spend their time (sampled stacks).

Still open: the data folder on the internal drive would help most; fewer polls (one status call or pushed updates);
pages left keep their elements (about 76k after visiting all); `/api/mcp`, `/api/search` (checks each row on disk),
`/api/recorder` are 0.6–1.5 s; the preview maker's `os.nice` lowers the whole server's priority.

---

# Arkstead performance check — 2026-12-06

How it was measured: a script opened 10, 100 and 1000 simulated browser tabs against the Arkstead server on the same Mac. Each tab loaded the page and the Library, then polled like a real tab does: overview, jobs and discs every 3 s, devices every 6 s, and the review list every 15 s. Only reads (GET) were sent; nothing was changed. Each run lasted 30 s.

The client and server ran on the same Mac, so the 1000-tab numbers include the load of the test itself.

## Results

| Open tabs | Before: failed requests | Before: median / slowest 5% | After: failed requests | After: median / slowest 5% | Data sent per 30 s, before → after |
|---|---|---|---|---|---|
| 10 | 0 | 2 ms / 514 ms | 0 | 1 ms / 20 ms | 18 MB → 5 MB |
| 100 | 86 (3%) | 4 ms / 4.2 s | 0 | 1 ms / 5 ms | 186 MB → 51 MB |
| 1000 | 28,451 (82%) | — / — | 140 (0.7%) | 1 ms / 765 ms | — |

Slowest single calls under 100 tabs, before the fixes: Library had a median of 6 s and Review a median of 3 s.

## What was slow, and the fix for each

1. **Small connection queue.** The server let only 5 connections wait. Once a few dozen tabs polled at the same time, the rest were turned away, which caused all of the "before" failures.
   - Fix: the server now asks for a 512-connection queue.
   - macOS still caps it at 128 (`kern.ipc.somaxconn`). Raising that cap is a system setting and was left alone.
2. **A new connection for every call.** Each call opened and closed its own connection (HTTP/1.0).
   - Fix: the server speaks HTTP/1.1 keep-alive, so a tab reuses one connection.
3. **Nothing was compressed.**
   - The page went from 1.1 MB to 308 KB.
   - The devices status, polled every 6 s, went from 99 KB to 18 KB.
   - All JSON answers over 1.4 KB are now gzipped. When many tabs ask for the same answer, it is compressed once.
4. **Unchanged answers were sent again in full.**
   - Fix: every GET answer now carries a fingerprint (ETag). A tab asking again receives "not changed" (304, a few bytes) instead of the whole answer.
5. **Every tab redid the same work.** Library, Review, devices and jobs were rebuilt for each request; with 100 tabs, Library alone took 6 s.
   - Fix: one shared result is used across tabs, rebuilt at most once every 1–3 s by one worker while the others get the last result.
   - Any change you make clears these caches at once, so you never see a stale list after an action.
6. **Video and music streaming.**
   - Files are now sent by the operating system (`sendfile`) instead of being copied through Python 1 MB at a time.
   - The browser may keep what it has already played, so seeking back or replaying doesn't fetch it again.
   - Seeking still works (206 partial answers).
   - A 370 MB home video opens in about 0.2 s. Seeking takes about 1 s, which is the drive's speed.
7. **Photo and video thumbnails were PNG.** They averaged 172 KB each, and a large preview could be 2.7 MB.
   - Fix: thumbnails are now JPEG, averaging 22 KB, roughly 8× smaller.
   - Existing thumbnails are converted once, in the background or on first view. The old PNG cache file is replaced; it is Arkstead's own cache and holds no originals.
8. **Database indexes.** Plan and archive rows are looked up by archive path when you move things, but that column had no index.
   - Fix: added indexes `plan_dest` and `archive_dest`. Today's tables are small (about 6,000 rows), so this matters as the archive grows.

## Still open

- **1000 tabs opening at the same instant.** 0.7% of first Library loads time out because macOS accepts at most 128 waiting connections.
  - This only happens when hundreds of tabs connect in the same instant; tabs that open a few seconds apart are fine.
  - Raising the cap needs an administrator setting: `sudo sysctl -w kern.ipc.somaxconn=1024`. It is your choice; Arkstead doesn't change it.
- ~~The History page re-asks for missing album covers on every refresh.~~ Fixed: it remembers covers that aren't there and only redraws rows that changed.
- **Python handles one piece of work at a time.** At around 1000 busy tabs, the processor becomes the limit. Going further would need a different server design: several worker processes, or pushing updates to tabs instead of having them poll.
- **Streaming speed is set by the drive.** Full-file reads ran at 35–73 MB/s.
