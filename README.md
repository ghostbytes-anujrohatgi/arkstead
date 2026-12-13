# Arkstead

A home media archive that runs on your own Mac. Arkstead rips your CDs and DVDs, copies photos, home videos and music in from old drives, checks every file twice, and files it all into one archive drive. Then it helps you use what you have: browse and play it, build playlists that you can carry ("cassettes"), keep music players in sync, and point Jellyfin or Plex at it.

It never deletes or moves your originals. It only ever copies, and every action goes in an audit log.

## What it does

- **Disc station.** Put a disc in and Arkstead identifies it by its track layout (MusicBrainz, GnuDB, Deezer, iTunes, all free). It rips audio CDs to FLAC with cd-paranoia, images DVDs, verifies the copy, files it and ejects the disc. Damaged discs are read as far as they go and can be resumed later.
- **Sources → Archive.** Copy from any number of drives and folders into one archive. A plan shows what happens to each file before anything is copied. Sources are only ever read.
- **Library and search.** Browse, play and view everything. Filter by quality, format, year, tags or favorites. Export or copy what you pick.
- **Song tags.** Free genre look-ups, plus your own tags (for example "instrumental"). You review them, and your choices always win.
- **Views.** Folder layouts built from links (for example `{artist}/{year} - {album}`). They take no extra space and update themselves.
- **Cassettes and devices.** Playlists that follow a view or a search, with version history. Share one as a cover with a QR code: another Arkstead scans it and rebuilds the cassette from the songs it has. Put them on any music player, SD card or USB stick. A player that's short on space gets a trimmed copy, converted lossless-to-lossless only if you allow it.
- **Media servers.** Jellyfin and Plex see the parts of the archive you choose. NSFW material is always kept out.
- **Backups.** A verified mirror of the whole archive on a second drive. Nothing is ever deleted from it.
- **AI & MCP.** An MCP server so an assistant like Claude can search the archive, build views and sync devices, under the same guardrails, with every call audited.

## Requirements

- macOS (it uses `diskutil`, `drutil`, `afconvert`, Quick Look and Finder).
- Python 3.10 or newer (3.12 is what it's tested on). The standard library only, with no pip installs.
- Optional tools (Homebrew, MacPorts or your Linux packages) that unlock more features. `./arkstead tools` lists
  what's found and what's missing:

  | Tool | What for |
  | --- | --- |
  | `flac`, `metaflac` | CD rips, tags |
  | `cd-paranoia` | Reading audio CDs |
  | `ffmpeg`, `ffprobe` | Video details, thumbnails, conversions |
  | `dvdbackup`, `ddrescue` | DVD images and damaged discs |
  | `fpcalc` | Identifying loose tracks by sound (AcoustID) |
  | `mkvpropedit`, `exiftool` | Video and photo tags |

## Download and run

Each release has a ready-to-run folder for macOS (Apple silicon or Intel), Linux (x64 or arm64) and Windows (x64),
with its own Python inside, so there's nothing to install first:

```bash
tar xzf arkstead-macos-arm64.tar.gz && cd arkstead-macos-arm64
./arkstead serve
```

On Windows, unzip it and run `arkstead.cmd serve`. On macOS, a file downloaded with a browser is blocked the
first time; run `xattr -dr com.apple.quarantine arkstead-macos-arm64` once (or download it with `curl -LO`).
The programs Arkstead uses come inside: ffmpeg, ffprobe, flac, metaflac, exiftool and fpcalc everywhere, and on macOS
also cd-paranoia, ddrescue and dvdbackup for reading discs (which needs macOS for now). Their licences are in
`app/licenses`; each release also carries their sources. Encrypted DVDs need libdvdcss installed separately
(`brew install libdvdcss`); it's never bundled.

With Docker (Linux), the archive is a folder you mount:

```bash
docker run -d --name arkstead --network host -v "/path/to/Media Archive:/archive" ghcr.io/ghostbytes-anujrohatgi/arkstead
```

## Run it from the code

```bash
git clone https://github.com/ghostbytes-anujrohatgi/arkstead.git
cd arkstead
./arkstead serve
```

Other commands: `./arkstead status` (running? where's the archive? what's missing?), `./arkstead tools`,
`./arkstead serve --port 8788 --archive "/Volumes/YourDrive/Media Archive" --station` (`--station` also starts the
Bring in disc station). Arkstead finds its programs in `ARKSTEAD_TOOLS` (a folder you set), then `bin/` next to the
code, then your PATH and the usual Homebrew/MacPorts/Linux places.

Open http://127.0.0.1:8787. The first time, Arkstead asks where your archive is. Pick an existing folder, or a new empty one to start an archive (the drives that are plugged in are suggested). It never guesses, and it never moves or changes what's already in that folder.

Your choice is saved in `data-location.json` next to the code. That file is personal and git ignores it. Arkstead keeps its own records (catalog, disc records, settings, logs) in `_system` inside the archive folder, and you can move them from the Settings page later. Nothing about you, your archive or your discs lives in the code folder.

To skip the question, set `ARKSTEAD_ARCHIVE="/Volumes/YourDrive/Media Archive"` (and optionally `ARKSTEAD_DATA` for the records). You can also keep the code at `<archive>/_system/archiver`, and it finds the archive by itself.

The cover-cleanup helper and the QR code reader are written in Swift. Build them with:

```bash
mkdir -p bin && swiftc -O tools/covertool.swift -o bin/covertool && swiftc -O tools/qrread.swift -o bin/qrread
```

### MCP server (optional)

```bash
claude mcp add arkstead -- python3 -I /path/to/arkstead/mcp_server.py
```

## Rules it always follows

- Originals are never deleted or moved. Everything is a copy, checked with sha256.
- NSFW material stays out of media servers and devices. How it's handled is a personal setting that an AI can't change.
- Only files Arkstead put on a device are ever replaced. Your own files there are left alone.
- Online look-ups use free services with no account and no key. Only the album or track being looked up is sent. The exception is GnuDB, which asks every app for a contact e-mail, so it stays off until you add your own in Settings.

## Support the project

Arkstead is free. If it saves your collection, a tip helps keep it going (links coming soon).

## License

[PolyForm Noncommercial 1.0.0](LICENSE). Free to use, change and share for anything that isn't commercial: personal use, hobby projects, research, schools, charities and public institutions. Selling Arkstead or using it in a paid product or service needs a separate license. Open an issue to ask.
