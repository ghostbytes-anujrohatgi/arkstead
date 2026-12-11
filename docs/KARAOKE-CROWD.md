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
With exactly two singers scoring (not in practice), a tug-of-war bar shows each singer's share of the points.

## Line stars
When a lyric line ends, each singer gets 0–3 stars for the notes they hit in it (85 % = ★★★, 60 % = ★★,
30 % = ★). Lines with fewer than two notes aren't judged. The total is on the card, on the TV, in the results
and in the saved run.

## Not yet
The end-of-night leaderboard and the "You're on!" call wait for the owner's review.
