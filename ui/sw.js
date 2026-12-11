// Arkstead's offline copies on a phone ("Take tonight's songs with me" in Karaoke).
// Songs the owner took along are kept in Cache Storage; when the page asks for one (/api/play), the copy on the
// phone answers first, so a weak signal or none doesn't stop the song. Anything else goes to the home server as usual.
// Browsers only run this on https (the away-from-home address) or on the Mac itself.
const CACHE = "arkstead-offline-v1";
const key = path => "/offline/audio?path=" + encodeURIComponent(path);

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));

self.addEventListener("fetch", e => {
  const r = e.request;
  if (r.method !== "GET") return;
  const u = new URL(r.url);
  if (u.origin !== location.origin || u.pathname !== "/api/play") return;
  const path = u.searchParams.get("path");
  if (!path) return;
  e.respondWith(fromCopy(r, path));
});

async function fromCopy(req, path) {
  let hit = null;
  try { hit = await (await caches.open(CACHE)).match(key(path)); } catch (err) {}
  if (!hit) return fetch(req);
  const blob = await hit.blob(), type = hit.headers.get("Content-Type") || blob.type || "audio/mp4", size = blob.size;
  const range = req.headers.get("Range");
  const m = range && /bytes=(\d*)-(\d*)/.exec(range);
  if (!m || (!m[1] && !m[2])) {
    return new Response(blob, { status: 200, headers: { "Content-Type": type, "Content-Length": String(size), "Accept-Ranges": "bytes", "X-Arkstead-Copy": "phone" } });
  }
  let start, end;
  if (m[1]) { start = +m[1]; end = m[2] ? Math.min(+m[2], size - 1) : size - 1; }
  else { start = Math.max(0, size - +m[2]); end = size - 1; }
  if (start > end || start >= size) return new Response(null, { status: 416, headers: { "Content-Range": "bytes */" + size } });
  return new Response(blob.slice(start, end + 1, type), { status: 206, headers: {
    "Content-Type": type, "Content-Length": String(end - start + 1), "Content-Range": `bytes ${start}-${end}/${size}`,
    "Accept-Ranges": "bytes", "X-Arkstead-Copy": "phone" } });
}
