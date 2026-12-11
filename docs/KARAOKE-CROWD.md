# Karaoke: characters, the crowd, duets and stars

Everything here is in the Karaoke plugin (`plugins/karaoke.arkplugin/`), plus the guest phone page and the TV page.

## Characters
- Every singer has a character: ghost, frog, cat, bunny, octopus, panda or husky. A new singer gets the next one
  nobody is using. Tap a singer's card › Character to pick another, shift its colours, and put on up to three
  things to wear (one per spot: head, eyes, neck, ear, back).
- Things that don't suit a character are greyed out with the reason (no bow tie on the frog, bunny or husky; no cape
  on the octopus). Each item sits on that character's own snap point, at its size and tilt (`av/avatars.js`, the
  same numbers as the design's `snaps.json`).
- The characters move by themselves (bob, hop, sway) and dance or cheer when something happens. With "reduce
  motion" on, they keep still.
- The art is in `av/` (plain SVG, no scripts). The guest phone and TV pages load it from `/k/av/<name>`, which
  works only while Karaoke is on.

## The crowd (cheering from phones)
- When guests join with the QR code they choose **Sing and cheer** or **Just cheer**, and pick a character.
- Cheers: make them dance, say something, confetti, hearts, spotlight, clap. Sayings come from a set list, so
  nothing typed ever reaches the screen. One cheer every 3 seconds per phone.
- Pop-ups appear low on the screen, never over the line being sung.
- The host can turn cheers off, or any one kind (Up next › ⋯ › Cheers from phones). These changes are logged
  like the other queue settings.
- Cheers are kept in memory only, for about a minute, and are gone when karaoke for guests ends.

## Crowd meter
Cheers, hits, streaks and three-star lines fill it, and it slowly empties. When it's full everyone's character
cheers, there's confetti, and it drops back to a third.

## Duet battle bar
With exactly two singers scoring (not in practice), a tug-of-war bar shows each singer's share of the points,
with each singer's character at their end; whoever is ahead is drawn a little bigger.

## Line stars
When a lyric line ends, each singer gets 0–3 stars for the notes they hit in it (85 % = ★★★, 60 % = ★★,
30 % = ★). Lines with fewer than two notes aren't judged. The total is on the card, on the TV, in the results
and in the saved run.

## Characters wear their things everywhere
Worn things move with the part they sit on: the cat's hat and glasses tilt with its head, the husky's and
bunny's ear clips follow the ears, the octopus's hat bobs with its head. Characters show on the singer cards,
the picker, results, cheers, the TV chips, the duet bar, the queue (host, phones, the TV's Up next), the
leaderboard and "You're on!". A song the host queued has no character; its row keeps the same spacing.

## End-of-night leaderboard
⋯ › Tonight's leaderboard, and by itself when the host ends karaoke for guests. Tonight is every scored run
(practice doesn't count) from the last day, back to the first break of three hours or more. Points add up per
singer. Badges are for fun moments, not just top scores, and everyone who sang gets at least one: longest
streak, most in tune, most line stars, most songs, first song of the night, or a grade on their best song. The
winner's character wears the crown when their head is free. While it's open, the TV shows it too.

## "You're on!" and After your song
When a guest's song starts, their phone shows their character, "You're on!", the song, and buzzes once (phones
that allow it). It shows once per song, even if the page reloads. "Cheer them on" is hidden during your own
song. When the song ends, the host page sends that guest their points, grade and one badge ("Best score so far
tonight", "Longest streak so far tonight", …), which their phone shows as "After your song". It's kept in memory
only, for 30 minutes, and is gone when karaoke for guests ends.

## Singers without a mic

Anyone can sing without a mic: ＋ Add a singer › "Add a singer without a mic" asks only for a name and a character
(it's offered even when the browser can't use mics, e.g. on a phone over plain http). They are on the stage and in the
queue, on the TV, in the duet bar and on tonight's leaderboard. Their card says "Add a mic to score" and has a 👏 button:
cheers for them fill the crowd meter, and when two singers share a song and neither is scoring, the duet bar is split
by cheers. A song that plays at least 30 seconds with them on stage is kept as a small "sung" record (no score, no
pitch trace: `Runs/<key>/<id>.json` with `"sung": true`), so the leaderboard lists them with "N songs" and badges
such as "Most cheered". Sung records never show up as ghosts to practise against. Their card's menu can give them a
mic later; from then on they score.

## Who's singing?

Before a song the stage shows "Who's singing?": everyone's character (tap to change name, character or mic), an add
tile, and a big "Choose a song" button (plus "Sing what's up next" when the queue has songs). The song list no longer
opens on its own when Karaoke opens.

## Looks: themes, what's behind the words, stage characters, sounds

⋯ › Look. Saved with Karaoke's settings and used by the TV too (the browser TV page and the AirPlay/Cast/DLNA video).

* Themes: **Neon night** (default: glowing pink and cyan, a moving grid floor), **Stage lights** (warm red curtain,
  sweeping spotlights, gold sung words), **Arcade** (green and yellow, square blocks, monospace lyrics, scanlines)
  and **Calm** (Arkstead's quiet look). Each has its own words for Perfect! and the streak call-outs
  (Bravo! / Standing ovation!, PERFECT / COMBO!, Glowing! / Electric!).
* Behind the words: **Auto** (the song's music video if the archive has one, else its album cover, else the theme's
  scene), Theme scene, Album cover (blurred behind, small and sharp in a corner), Visualizer (bars in the theme's
  colours that move with the song), Music video, Plain. Only files already in the archive: nothing is downloaded.
  A music video is a `video` item (not private, not NSFW) whose title or name has the song's title as whole words and
  whose title, name, artist or path has the artist. It plays muted and dimmed, in step with the song when the lengths
  match. Videos over 300 MB aren't copied into the page (the TV still plays them).
* Stage characters: the karaoke characters run across, peek in from the sides and hop; one jumps in with a word on a
  streak, a Perfect!, three stars, or a cheer; a few run across together when the crowd goes wild. On or off per theme
  (Calm starts off). Never while practising.
* Scoring sounds (off unless switched on): short chimes made on the spot for Perfect!, streaks, three stars, cheers,
  a full crowd meter and the results. None were in the design; they are an extra.
* With "Reduce motion": no moving backdrop, no running characters, a still visualizer, and a cover instead of a video.

The TV page measures its own sound for the visualizer (after its Start button); the host page reads the song once to
measure it and never plays it twice. On AirPlay, Cast and DLNA the video is made with the chosen look (ffmpeg's
`showfreqs` for the visualizer, the music video looped underneath, or the blurred cover).

## The album cover, on every screen

The song's own cover from the archive (the picture in its album folder) shows with every look, not only with the
"Album cover" background, and never on the line being sung: big above the title before the words start, then small
in a corner while singing.

* Karaoke page (host): the frame can't fetch, so `ark.cover` (a server ask, `index:read`, private songs refused)
  hands the picture over as data, shrunk when big. Small in the top-right corner, tucked into the corner of the
  notes strip when that shows.
* TV in its browser: loaded from `/tv/<token>/cover` (only the current song's cover, only for that TV link).
  Small in the bottom-left corner.
* AirPlay, Cast and DLNA: drawn into the video's pictures on this Mac (big on the title card, then 120 px top right).
