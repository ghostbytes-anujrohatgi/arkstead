# Arkstead Control

A small menu-bar (Mac) / tray (Windows, Linux) app that starts the Arkstead server, watches it and opens the web pages.
It never shows music or discs itself: the web pages are the whole app.

| Menu | What it does |
|---|---|
| Status line | Running / Starting / Crashed / Stopped, the address, the disc station, free space |
| Open Arkstead | Opens the pages in the browser, or in Control's own window if that's ticked |
| Start / Stop / Restart server | Only for the server Control started. A server started some other way shows "started outside Control" and is left alone |
| Start when I log in | A login item (Mac), Run key (Windows) or autostart entry (Linux) |
| Keep the server running when Control quits | On by default |
| Show the server log | The server's output, kept beside Control's settings |

If a server Control didn't start goes away (a launch agent restarting it, say), Control waits a minute for it to
come back before starting its own. If the server Control started stops by itself, Control starts it again after 2, 4, 8, 16 s. After 5 crashes in 10 minutes it stops trying
and says so.

**Settings** are in `control.json`. Choose "Show Control's settings file" from the menu to find it.

| Setting | Default |
|---|---|
| `port` | 8787 |
| `server` | Empty: the server inside the app, then this git checkout's `arkstead` |
| `archive` | Empty: the server's own choice |
| `keep_running` | `true` |
| `start_server` | `true` |
| `own_window` | `false` |

You can also point Control at a server with the `ARKSTEAD_SERVER` environment variable, or at a different settings file
with `ARKSTEAD_CONTROL_CONFIG`.

## Build

```bash
cd control
cargo build --release              # the program
cargo install tauri-cli --version "^2" --locked
cargo tauri build --bundles app    # Mac: target/release/bundle/macos/Arkstead Control.app
```

Linux needs `libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev`. The icons are drawn by
`python3 make_icons.py`.
