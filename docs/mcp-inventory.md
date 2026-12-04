# Arkstead MCP inventory

What every Arkstead feature maps to in the MCP server (`mcp_server.py`, v1.1.0, 101 tools).
"W" marks a tool that changes something; those are hidden when the user turns off *allow writes* on the AI & MCP page.

The rules for assistants:

- **Every call is audited.** Each call is written to `_system/logs/audit.jsonl` (`event: mcp-call`, group "mcp" on the Audit log page).
- **NSFW is hidden by default.**
  - Rows, paths and discs marked NSFW are dropped or refused.
  - Log and report lines that mention NSFW are removed.
  - Only counts are ever shown.
- **Assistants only propose.**
  - They can scan a source and make a plan.
  - Approving and copying always happen in the app.
- **Devices.**
  - Only `sync_device` writes to a device, plus `swap_device_view` when given `sync_now`. Both predate this change.
  - New device tools only change the app's settings for the device (`set_device_cassettes`), read from it, or copy *from* it into the archive (`rescue_from_device`).

Endpoints are on `http://127.0.0.1:8787`. `POST x {action}` means a POST to `/api/x` with that action in the body.

## Library, browse and search

| Feature | Endpoint | MCP tool |
|---|---|---|
| Archive overview (drives, sources, counts) | GET overview, library | `archive_overview` |
| Album list by shelf | GET library | `library_albums` |
| Album page (tracks, stacks, completeness) | GET album | `album_tracks` |
| Search everything | GET search | `search_media` |
| Photos and home videos gallery | GET gallery | `browse_gallery` |
| Favorites: list | GET favorites | `list_favorites` |
| Favorites: set | POST favorite | `set_favorite` (W) |
| Share info and open-in links | GET share | `share_info` |
| Rescan the index | POST index | `refresh_index` |
| Library "Rebuild" | POST library-rebuild | `refresh_index` (same index rebuild) |
| Index state | GET library-state | `library_index_state` |
| Album covers, thumbnails, cassette images | GET cover, thumb, cover-preview, cassette-image | missing: binary images, not useful over MCP |
| Cover editor | POST cover-edit | missing on purpose: writes cover files into albums; done in the app |

## Find & select

| Feature | Endpoint | MCP tool |
|---|---|---|
| Picked basket (rows to songs) | POST pick-resolve (read-only) | `resolve_picked_songs` |
| Does a search fit on my devices? | GET search-fit | `search_fit` |
| Export picked or matching files | POST/GET export | `export_media` (W), `export_status` |
| Mark selection NSFW / not NSFW | POST nsfw-mark | missing on purpose: moves files and decides special handling |
| Move selection to the Trash | POST trash | missing on purpose: deletion |

## Views

| Feature | Endpoint | MCP tool |
|---|---|---|
| List | GET views | `list_views` |
| Preview | POST views {preview} | `preview_view` |
| Save | POST views {save} | `save_view` (W) |
| Build | POST views {build} | `rebuild_view` (W) |
| Delete (links only) | POST views {delete} | `delete_view` (W) |
| Export structure | POST views {export} | `export_view_structure` |
| Songs only on streaming | GET view-streaming | `view_streaming_only` |

## Tags

| Feature | Endpoint | MCP tool |
|---|---|---|
| Review a tag, plus counts | GET tags, POST tags {counts} | `song_tags` |
| Set or unset a tag on picked songs or an album | POST tags {set} | `set_song_tag` (W) |
| Online tag look-up | POST tags {lookup} | `lookup_song_tags` (W) |

## Cassettes

| Feature | Endpoint | MCP tool |
|---|---|---|
| Shelf (list) | GET devices → cassettes | `list_cassettes` |
| Make or change | POST devices {cassette-save} | `save_cassette` (W) |
| Quick cassette: options | POST devices {cassette-quick-options} | `quick_cassette_options` |
| Quick cassette: preview | POST devices {cassette-quick-preview} | `quick_cassette_preview` |
| Quick cassette: make | POST devices {cassette-quick} | `make_quick_cassette` (W) |
| History and one version | POST devices {cassette-history, cassette-version} | `cassette_history` |
| Restore a version | POST devices {cassette-restore} | `restore_cassette_version` (W) |
| Tags | POST devices {cassette-tags} | `set_cassette_tags` (W) |
| Playlists inside a cassette | POST devices {cassette-playlists} | `set_cassette_playlists` (W, picked paths) |
| Follow its source again | POST devices {cassette-follow} | `follow_cassette_source` (W) |
| Read a shared code (text) | POST devices {cassette-read} | `read_cassette_code` |
| Read a shared code (from a picture) | POST devices {cassette-read, image} | missing: needs an uploaded picture; paste the code text instead |
| Share card or image, reveal share file | POST devices {cassette-share, cassette-image, cassette-reveal-share} | missing: makes image files and opens Finder; done in the app |
| Take off the shelf | POST devices {cassette-delete} | missing on purpose: removes songs from devices at their next sync |
| Adopt a cassette found on a card | POST devices {cassette-adopt} | missing: needs the physical card in hand; done in the app |

## Players and devices

| Feature | Endpoint | MCP tool |
|---|---|---|
| Devices and drives | GET devices | `list_devices` |
| Preview a sync | POST devices {plan} | `preview_device_sync` |
| Sync | POST devices {sync} | `sync_device` (W, existing) |
| Sync progress | GET devjob | `device_sync_status` |
| Swap view | POST devices {swap} | `swap_device_view` (W, existing) |
| Which cassettes a device carries | POST devices {device-cassettes} | `set_device_cassettes` (W, add/remove ids; settings only) |
| Fit report | POST devices {fit-report} | `device_fit_report` |
| Stop a sync | POST devices {sync-stop} | `stop_device_sync` (W) |
| Eject | POST devices {eject} | `eject_device` (W) |
| Copy back from a device | POST devices {rescue} | `rescue_from_device` (W, the device is only read) |
| Add or forget a device; set up or rename an SD card | POST devices {save, forget, card-setup, card-rename} | missing on purpose: device setup writes labels and folders; done in the app |
| Layout preview | POST devices {layout-preview} | missing: part of the setup dialog |
| Play queue for an album or file | GET playlist | `play_queue` |
| Open in a Mac app, or show in Finder | POST open, open-file, reveal | `open_on_mac` |
| In-browser playback stream | GET play | missing: audio stream, not useful over MCP |
| Player EQ and ear adjustment: read | GET player-eq | `player_eq` |
| Player EQ: change presets | POST player-eq | missing: a listening preference the user sets by ear |

## Media servers

| Feature | Endpoint | MCP tool |
|---|---|---|
| Status, libraries, NSFW kept out | GET servers | `list_media_servers` |
| Rescan | POST servers {refresh} | `refresh_media_server` (W) |
| Add a server or library; forget a server | POST servers {save, add-library, forget} | missing on purpose: needs the server's token (keys are entered by the user) |

## Disc station

| Feature | Endpoint | MCP tool |
|---|---|---|
| Status, recent discs, retries | GET discs, retry | `disc_station_status` |
| Rip log, evaluated | GET disclog | `disc_log_evaluation`, resource `arkstead://disc/<id>/log` |
| Disc history | GET disc-history | `disc_history` |
| Name dialog data | GET discinfo | `disc_info` |
| Search online by name | GET disc-search | `search_disc_online` |
| Recognise by sound (disc or per track) | POST disc {fingerprint, identify-tracks} | `fingerprint_disc` |
| Name a disc | POST disc-name | `name_disc` (W, existing) |
| Start, stop, skip, abort, eject | POST disc {start, stop, skip, abort, eject} | missing on purpose: never control the station |
| Station settings, AcoustID/GnuDB tests | POST disc {settings, acoustid-test, gnudb-test} | missing on purpose: settings, keys and e-mail |
| Reject a data disc, clear staging, finish from image, label, NSFW flag | POST disc {reject, clear-staging, finish, label, nsfw} | missing on purpose: user decisions (reject trashes images; staging clear deletes) |

## Needs you

| Feature | Endpoint | MCP tool |
|---|---|---|
| Everything waiting on the user | GET review | `needs_you` |
| Accept, clear, restore | POST review | missing on purpose: these are the user's decisions |
| Suggested prompt | n/a | prompt `what_needs_me` |

## Import, sources and plans

| Feature | Endpoint | MCP tool |
|---|---|---|
| Import history | GET imports | `list_imports` |
| Import a folder (Import page) | POST import/start | replaced by `scan_source` + `plan_source`. The page's quick import approves and copies in one go, so it is not offered. |
| Upload dropped files; Mac folder picker | POST import/upload, import/pick | missing: browser upload and a GUI dialog |
| Add a source and scan it | POST scan | `scan_source` (W, reads the source only) |
| Plan, report, dry run, fingerprint, preview tag fixes | POST run {plan, report, dry-run, fingerprint, retag-preview} | `plan_source` (W) |
| Approve, apply, approve & apply, retry, retag | POST run {approve, apply, approve-apply, retry, retag} | missing on purpose: approving and copying are the user's |
| Plan in numbers and groups | GET summary, plan-groups | `plan_summary` |
| Plan rows | GET plan | `plan_rows` |
| Plan report | GET report | `plan_report` |
| Plan edits (NSFW, skip, keep, type) | POST plan-edit | missing on purpose: stored as rules |
| Destination folder list | GET plan-areas | missing: a helper for the plan-edit dialog |
| Fingerprint matches: list | GET fp | `fingerprint_matches` |
| Fingerprint matches: accept or reject | POST fp {accept, reject} | missing on purpose: approving |
| Fingerprint matches: save the AcoustID key | POST fp {key} | missing on purpose: API keys |

## Identify, floating songs, complete albums

| Feature | Endpoint | MCP tool |
|---|---|---|
| Unnamed songs | GET unknown-songs | `unknown_songs` |
| Listen (AcoustID) and results | POST identify {listen, results} | `identify_songs` |
| Apply names | POST identify {apply} | missing on purpose: writes tags and moves files after the user checks |
| Floating songs to file | GET tidy | `floating_songs_preview` |
| File floating songs | POST tidy | missing on purpose: moves files; done in the app |
| Incomplete albums, one album's status | GET complete | `incomplete_albums` |
| Link a track list | POST complete {link} | `link_album_tracklist` (W) |
| Store check for ghost songs | POST complete {store, store-job} | `check_album_in_store` (W) |
| Unlink a track list | POST complete {unlink} | missing: rarely needed; done in the app |

## Re-buy and ownership

| Feature | Endpoint | MCP tool |
|---|---|---|
| Re-buy report | GET rebuy | `rebuy_report` |
| Carts per store | GET rebuy-carts | `rebuy_carts` |
| Store look-up | POST rebuy {check} | `rebuy_check_stores` (W, buys nothing) |
| Mark an album | POST rebuy {mark} | `rebuy_mark` (W) |
| Mark all | POST rebuy {mark-all} | missing: bulk decision; done in the app |
| Re-buy rules (minimum quality, vendors) | POST rebuy {rules} | missing on purpose: rules |
| Rescan | POST rebuy {rescan} | `refresh_index` |
| Ownership status | GET ownership | `ownership_status` |
| Coverage check | POST ownership {check} | `ownership_check` (W) |
| Answer for one album | POST ownership {answer} | `ownership_answer` (W) |
| Set subscriptions; streaming keys | POST ownership {subs, keys} | missing on purpose: account settings and API keys |

## Lost & damaged discs and virtual CDs

| Feature | Endpoint | MCP tool |
|---|---|---|
| List | GET lost | `list_lost_discs` |
| One disc in detail | GET lost | `lost_disc_detail` |
| Add or edit | POST lost {save} | `add_lost_disc` (W) |
| Check again | POST lost {check} | `lost_disc_check` (W) |
| Mark a track | POST lost {mark} | `lost_disc_mark_track` (W) |
| Rescan the archive | POST lost {rescan} | `lost_discs_rescan` (W) |
| Build the virtual CD (links) | POST lost {virtual-build} | `build_virtual_cd` (W) |
| Music.app playlist | POST lost {apple-playlist} | `lost_disc_music_playlist` (W) |
| Mark all tracks | POST lost {mark-all} | missing: bulk decision; done in the app |
| Remove (kept aside) | POST lost {remove} | missing on purpose: removal |
| Open in Music | POST lost {open-in-music} | missing: opens a URL in the GUI |

## Insights, jobs, rules, backups, audit, integrations, mirror

| Feature | Endpoint | MCP tool |
|---|---|---|
| Health line | GET health | `health` |
| Recently added | GET recent | `recently_added` |
| Jobs and logs | GET jobs | `list_jobs` |
| Rules and guardrails | GET rules | `archive_rules` (read only; changing them is never offered) |
| Backups: info | GET appdata | `backups_info` |
| Backups: verify | POST appdata {check} | `check_backup` |
| Backups: make one | POST appdata {backup} | `make_backup` (W, copies only) |
| Backups: move the data folder, restore, switch, busy check, folder picker | POST appdata {move, restore, switch, busy, choose} | missing on purpose: these restart the app and replace data |
| Audit log | GET audit | `audit_log` |
| Integrations | GET integrations | `integrations_status` |
| Mirror: status | GET mirror | `mirror_status` |
| Mirror: run | POST mirror {run} | `run_mirror` (W) |
| Mirror: verify | POST mirror {verify} | `verify_mirror` |
| Mirror: preview a run | POST mirror {plan} | `preview_mirror` |
| Mirror: job progress | GET mirrorjob | `mirror_job` |
| Mirror: stop | POST mirror {stop} | `stop_mirror` (W) |
| Mirror: add, forget, eject | POST mirror {save, forget, eject} | missing on purpose: drive setup is the user's |
| AI & MCP page settings and self-test | GET/POST mcp | missing on purpose: assistants never change their own permissions |
| Where the archive is | GET where | used inside `open_on_mac` |

## Follow-ups

- `server.py` `api_mcp` keeps its own list of "destructive" tool names for the AI & MCP page. `mcp_server.DESTRUCTIVE` is now the source of truth, and `api_mcp` should read it. `server.py` wasn't touched here, because another session is editing it.
- Decide whether the older `sync_device` and `swap_device_view` (`sync_now`) should be limited too. They sync a device from the view the user set up, which doesn't fit the stricter rule "only write songs the user picked".

## Apple Music MCP helpers: verdict

These were checked by reading public READMEs and listings only. Nothing was installed, downloaded or run.

1. **"Apple Music MCP Server"** ([TomerBenShimol/apple-music-mcp-server](https://github.com/TomerBenShimol/apple-music-mcp-server))
   - **What it is:** MIT, FastMCP over stdio. It has 0 stars and no releases.
   - **How it works:** you sign in through a browser and it saves an Apple Music user token in plain text under `~/.config`. It then calls the music.apple.com web player's undocumented endpoints. That gives catalog search, adding songs to the library and full playlist editing. Reordering and importing files use JXA.
   - **The claims:** it really can add catalog songs. The "deduplicate" claim is really `duplicate_playlist`.
   - **Risks:** a long-lived token stored in plain text, undocumented endpoints that may break or breach Apple's terms, and an unknown single author.
   - **Verdict:** a reference for how the technique works, not a dependency.
2. **"Music MCP"** (menu-bar app by Coolplay GmbH, musicmcp.app and the Mac App Store)
   - **What it is:** free and closed source. It runs a local server with a token and has 23 tools: catalog search, queue, playback, create playlist, add to playlist and add to library (behind an "Allow Library Changes" switch).
   - **How it works:** it almost certainly uses MusicKit under the vendor's own developer account, which is why users don't need one.
   - **Risks:** binary only, "no data collected" is self-reported, and it is brand new with almost no reviews.
   - **Verdict:** the cleanest way today to add catalog songs without a developer account. Arkstead would have to act as an MCP client of a closed app, so offer it only as an optional, opt-in helper.
3. **MCP-AppleMusic** ([kennethreitz/mcp-applemusic](https://github.com/kennethreitz/mcp-applemusic))
   - **What it is:** MIT, about 90 stars, and looks stale.
   - **How it works:** it drives Music.app with `osascript -e`. It only sees songs already in the library and cannot add catalog songs.
   - **Risks:** user text goes into AppleScript without escaping (injection), and titles with commas break.
   - **Verdict:** avoid. Arkstead's own AppleScript playlist builder already does more.

Also seen: [epheterson/applemusic-mcp](https://github.com/epheterson/applemusic-mcp) is the most mature, but it was not one of the three the user shared. It uses the Safari music.apple.com session, which needs "Allow JavaScript from Apple Events" turned on. It also has several look-alike forks; treat those as possible lures.

**Recommendation:**

- Keep matching on the free, keyless look-ups Arkstead already uses (iTunes Search, Deezer, matched by track lengths).
- Keep building playlists with Arkstead's own escaped AppleScript for songs already in the library.
- For streaming songs not yet in the library, wait for MusicKit once the user has an Apple Developer account, as planned.
- If an interim route is wanted, the options are Music MCP as an opt-in external helper, or an in-house web-session approach studied from epheterson's code. Either should be marked experimental, and tokens should stay in the user's own config.
- Don't adopt any of the three as a dependency.
