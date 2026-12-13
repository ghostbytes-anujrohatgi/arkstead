# Installing Arkstead on Mac, Windows and Linux: plan

Status: steps 1 and 2 done, step 3 started.

## The shape

The browser stays the whole app. Everyone (the owner, family, guests, phones, TVs) uses Arkstead through the web pages,
as now. A desktop install adds two things around that:

| Part | What it is | Language |
|---|---|---|
| **Arkstead server** | Today's `server.py` and friends, with its own Python and tools inside. Runs with no window. | Python (as now) |
| **Arkstead Control** | A small menu-bar (Mac) / tray (Windows, Linux) app. It starts and watches the server and holds the settings that must work when the server is off. | Rust, Tauri |

Control is not a second Arkstead. It never shows music, discs or Needs you: it has an **Open Arkstead** button that
opens the web pages, either in the browser or in a plain window of its own (the same pages in a Tauri web view).

A machine with no screen (a NAS, a Linux box, a Raspberry Pi) runs only the server: Docker image or systemd service,
managed from the web pages.

### What Control does (owner only)

Things that need the computer itself, or have to work when the server is down:

- Start, stop and restart the server. Bring it back if it crashes (with a short wait between tries), and say so.
- **Start when I log in** and **Keep running when Control is closed**.
- Server status: running / starting / crashed, address, how many people are connected, the disc station.
- **Data folder:** where Arkstead keeps its data, move it (the existing `appdata.switch`), "drive not plugged in" state.
- **Port and network:** the port, local network on or off, the secure address. Changes the server can't make while running.
- **Permissions helper (Mac):** checks that Arkstead can read and write its drives, and walks through Full Disk Access
  with a button that opens the right System Settings page.
- Logs: open, copy the last crash for a bug report.
- Updates: check, download, install, restart the server.
- Recovery: a new owner passphrase if it's lost (signed-in owner on the same computer only), an uninstall that keeps data.

Everything else stays in the web pages' Settings, as now.

## No Apple Developer account

Without the paid account the Mac app can't be notarized. What that means and how we deal with it:

1. **First open.** macOS blocks a downloaded app that isn't notarized. People open it once with right-click › Open or
   System Settings › Privacy & Security › Open Anyway. The download page shows those two steps with pictures.
2. **Free signing.** Apple Silicon needs every app signed. We sign with our own certificate (free, made once, kept in
   GitHub's secrets) instead of a throwaway signature that changes with every build. That matters because macOS
   ties Full Disk Access to the signature: with the same certificate each update keeps the permission. (Today the
   permission belongs to Homebrew's Python path and breaks when Homebrew updates Python.)
3. **The server runs inside the app bundle** (`Arkstead.app/Contents/Resources/server/`). Control starts it as its own
   child or through a login item, so macOS sees one app, "Arkstead", for permissions.
4. **Command-line install, no warning at all:** a Homebrew tap *formula* (`brew install <tap>/arkstead`, then
   `brew services start arkstead`) and `pipx install arkstead`. Formulas install from source, so there's no first-open
   block. These suit people at home with a terminal; the app download suits everyone else.
5. **Updates** use Tauri's updater, which signs releases with its own key (free, not Apple's).

When there is an Apple Developer account later, the same build gets notarized and steps 1 and 4's caveats go away.

Windows is similar: no code-signing certificate means SmartScreen shows "Windows protected your PC", then More info ›
Run anyway. winget and Scoop installs avoid it.

## Per system

| | Mac | Windows | Linux |
|---|---|---|---|
| Download | `.dmg` | `.msi` | AppImage, `.deb` |
| Command line | Homebrew formula, pipx | winget, Scoop | pipx, Docker |
| Server runs as | child of Control, or a login item | child of Control, or a scheduled task at log-in | child of Control, or a `systemd --user` service |
| Start at log-in | login item | Run key | autostart / systemd |
| CDs | `cd-paranoia`, `drutil`, `diskutil` (as now) | needs a Windows reader (see below) | `cd-paranoia`, `eject`, `blkid` |
| Speech (`say`) | built in | Windows speech | `espeak-ng` |

### Tools to bundle

The server itself is plain Python with no outside packages (the AirPlay / Google Cast helpers already install
themselves into their own environment). It calls these programs, which ship inside the app for each system:
`ffmpeg`, `ffprobe`, `flac`, `metaflac`, `fpcalc`, `cd-paranoia`, `ddrescue`, `dvdbackup`, `sox`, `lame`, `cdrdao`.
All are open source. Licences go in an "About · open-source parts" list.

Mac only, today: `drutil`, `diskutil`, `hdiutil`, `osascript`, `say`, `afplay` and the two Swift helpers in `tools/`.
Each needs a Linux and Windows stand-in, or the feature says "not on this computer".

### Hard parts

- **Reading CDs and DVDs on Windows.** No `cd-paranoia` there. Options: a Windows build of libcdio's
  `cd-paranoia`, or a small Rust reader. Check exact-read quality against a Mac rip before shipping.
- **Disc insert/eject events** differ per system (the station uses Mac tools for this today).
- **AirPlay, Google Cast and TV casting** need testing on each system (network discovery, firewalls).
- **Paths.** 17 files still name `/opt/homebrew` or `/usr/local/bin`. They have to look in the bundle first.

## Steps

1. **Self-contained server.** *(Done.)* One place (`tools.py`) finds every outside program: inside the bundle, then the
   system. Remove the Homebrew paths. Add `arkstead serve` / `arkstead status` commands. Works the same from a git
   checkout. (Python, small PRs.)
2. **Build the server per system.** *(Done: Python and the outside programs bundled, see packaging/programs.py.)* GitHub Actions makes a standalone server (python-build-standalone + the tools) for
   Mac arm64/x86, Windows x64, Linux x64/arm64. Plus a Docker image.
3. **Arkstead Control (Tauri).** *(First part done: `control/`. Start/stop, crash restart, log-in start, Open Arkstead in
   the browser or its own window, status, server log.)* Menu-bar/tray app: start/stop, crash restart, log-in start, Open Arkstead, status.
   Then the settings list above. Replaces the hand-made launch agent on the owner's Mac (switching over is the owner's choice).
4. **Installers and updates.** `.dmg` / `.msi` / AppImage / `.deb` from the same workflow, signed with our own keys;
   the download page with the first-open steps; Homebrew tap, winget, Scoop.
5. **Other systems' disc reading** (Windows and Linux readers, insert events).
6. **Rust where it's measurably slow.** Only after the speed test (`/perf`) points at computing, not waiting on the
   disk. Likely first: sound fingerprinting and archive scans, as Python modules written in Rust (PyO3), so nothing
   else changes.

## Not doing

- Rewriting the whole server in Rust: about 43,000 lines, months of work, and today's slowness is the USB drive and
  low memory (see PERFORMANCE.md), which Rust wouldn't change.
- A second full interface in Control. One interface, the web pages, everywhere.
