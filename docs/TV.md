# Show on TV and the guest queue (Karaoke)

## Ways to reach a TV

| Kind | How | Live scores on the TV |
|---|---|---|
| Apple TV (AirPlay) | One row, **AirPlay to a TV**: its tap opens Safari's own AirPlay list at once (iPhone, iPad or Mac), and the TV is picked there, once. The video sits in the plugin's frame (Safari opens the list only from a tap on the page that has the video) and is made as soon as the TV list opens, so it's usually ready before the TV is picked. No pairing; the phone stays the remote. In Safari, Apple TVs aren't listed on their own. | No |
| Google Cast (Chromecast, Google TV) | pychromecast tells the Default Media Receiver to play the HLS video. No Cast sender SDK and no hosted receiver. | No |
| DLNA (many Samsung, LG, Sony TVs) | SSDP finds MediaRenderers that take video; Arkstead sends `SetAVTransportURI` and `Play` with an MPEG-TS file made once the song is ready. | No |
| Any TV with a browser | The TV opens a short link (`http://<mac>:<port>/tv/ABC123`); the page plays the song and follows the phone. Wrong codes count towards the same lock-out as sign-ins. | Yes |
| No setup at all | iPhone Control Centre › Screen Mirroring, then make the karaoke page full screen. | Yes (it's a mirror) |

In a browser without Safari's AirPlay picker (Chrome, Firefox, …) Apple TV rows say "open on your iPhone to send here"
and show a QR code and short link to the karaoke page on the home network; the iPhone signs in and sends from there.

Looking for TVs: when a scan finds nothing and had trouble (the helper's first scan, while it is still loading, often
runs out of time) the server looks once more by itself. Notes are always plain words, never exception names.

Why not straight from the Mac to an Apple TV: tested on an Apple TV 4K (December 2026), tvOS accepts the play request
from pyatv (after pairing) but never loads the video, with an HLS stream or a plain MP4 alike. The code for it is kept
in `tvcast.py`/`tv_helper.py`, but the picker no longer offers it.

What the banner says, in order: "Pick your TV in Apple's AirPlay list" (with the video's progress: drawing the
lyrics n of N, making the first part) → "Starting on the TV…" → "Playing on the TV. This screen is the remote."
"Not on a TV yet" offers AirPlay again; Stop is always there. A step that doesn't move on for 30 s says so and offers a
way on (Try again, AirPlay again).

The video: lyric pictures are drawn by up to 6 JXA drawers in song order into a temporary folder on the Mac's own
disk and piped to ffmpeg as they appear (5 pictures a second, x264 ultrafast, 6 s HLS pieces), so the first pieces
are ready in about 2 s, not after every picture. The playlist handed out is the whole song from the first moment
(every piece is 6 s and the length is known), so players see an ordinary video that starts at 0 and can be moved in;
a piece that isn't made yet is waited for. DLNA's single file is only made for DLNA.

Timings: each song sent to a TV adds a line to `<data>/perf/tv.jsonl` (first picture, playable, all pictures, whole
video, and tap → playable / TV picked / playing as the page saw them). The /perf page shows them with medians.

The secret links of a video (`/tv/<long secret>/…`) never count as wrong sign-in tries: a TV or phone still asking for
the last video after Stop used to lock its address out for 10 minutes. The short code typed on a TV still does.

Everything stays on the local network: discovery is mDNS/SSDP, and videos are served by Arkstead to the TV.
Videos (only the HLS pieces) are made in `_Plugin Files/karaoke/TV/` and deleted when the song changes or the TV stops (and at start-up).
The lyric pictures are drawn with macOS's own text drawing (JXA), so no font or subtitle library is needed in ffmpeg.

## Setup

Google Cast (and the unused direct AirPlay path) use a helper that runs in `<data>/speakers-env` (the same environment as AirPlay speakers).

The owner sets it up from the app with one button, **Set up AirPlay & Cast…**: on Karaoke's card in Settings › Plugins,
in Karaoke's TV list, in the DJ's Speakers tab and on "Speakers on your network" in Plugins & features. It asks first,
then runs as a background task (Needs you › In the background shows each step): `helperenv.py` makes the environment
with the same Python that runs Arkstead and pip-installs the parts. pip's output goes to `<data>/logs/helper-setup.log`;
people only ever see plain words. It's logged in Decisions, and Undo removes the environment again (or the parts it
added to one that was already there). An environment that has pyatv but not pychromecast shows the same button.

By hand, if you'd rather (the app never shows these commands):

```
python3 -m venv "<data>/speakers-env"
"<data>/speakers-env/bin/python" -m pip install pyatv "srptools<2" pychromecast
```

Tested with pyatv 0.18.0 and PyChromecast 14.1.1 (with casttube 0.2.1), all MIT, from PyPI. DLNA and the
TV-browser page need nothing extra. Arkstead itself still needs no pip installs.

## Guest queue

- The host turns on guests from Karaoke's Queue panel; it needs network access to be on (Settings › People).
- Guests scan the QR code (or type the short address), type a name once, search karaoke songs and tap Queue it.
- Guests see only the karaoke search and the queue; private (NSFW) songs never show.
- Guests can move or remove only their own songs, unless the host turns on "Guests can reorder everything".
- Settings: songs per guest (default 2), lock the queue, show Up next on the TV.
- The queue is kept in `_Plugin Files/karaoke/Party/party.json`. Guest access ends when the host ends it.
