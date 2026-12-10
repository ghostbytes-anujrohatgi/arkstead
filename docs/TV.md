# Show on TV and the guest queue (Karaoke)

## Ways to reach a TV

| Kind | How | Live scores on the TV |
|---|---|---|
| Apple TV (AirPlay) | Through the AirPlay picker of the device you're on: Safari on an iPhone, iPad or Mac plays Arkstead's video of the song with its lyrics, and AirPlay sends it to the Apple TV. No pairing; the phone stays the remote. Apple TVs found on the network are listed, and picking one opens this way with its name as a hint. | No |
| Google Cast (Chromecast, Google TV) | pychromecast tells the Default Media Receiver to play the HLS video. No Cast sender SDK and no hosted receiver. | No |
| DLNA (many Samsung, LG, Sony TVs) | SSDP finds MediaRenderers that take video; Arkstead sends `SetAVTransportURI` and `Play` with an MPEG-TS file made once the song is ready. | No |
| Any TV with a browser | The TV opens a short link (`http://<mac>:<port>/tv/ABC123`); the page plays the song and follows the phone. Wrong codes count towards the same lock-out as sign-ins. | Yes |
| No setup at all | iPhone Control Centre › Screen Mirroring, then make the karaoke page full screen. | Yes (it's a mirror) |

Why not straight from the Mac to an Apple TV: tested on an Apple TV 4K (December 2026), tvOS accepts the play request
from pyatv (after pairing) but never loads the video, with an HLS stream or a plain MP4 alike. The code for it is kept
in `tvcast.py`/`tv_helper.py`, but the picker no longer offers it.

Everything stays on the local network: discovery is mDNS/SSDP, and videos are served by Arkstead to the TV.
Videos are made in `_Plugin Files/karaoke/TV/` and deleted when the song changes or the TV stops (and at start-up).
The lyric pictures are drawn with macOS's own text drawing (JXA), so no font or subtitle library is needed in ffmpeg.

## Setup

Google Cast (and the unused direct AirPlay path) use a helper that runs in `<data>/speakers-env` (the same environment as AirPlay speakers):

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
