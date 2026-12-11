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
