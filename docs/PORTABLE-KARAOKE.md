# Portable karaoke (away from home)

Sing with Arkstead on your phone anywhere: the songs come from your Mac at home through your own private
Tailscale network, the lyrics and scores show on the phone, and one or two USB mics plug into the phone.

## What to bring

- **Your phone** (an iPhone, including a foldable's big inner screen, or any phone with Safari or Chrome).
- **A mic**, one of:
  - one **USB-C mic** for one singer;
  - a **2-input USB-C audio interface** with two mics, for two singers;
  - a **dual wireless mic kit** whose receiver plugs in by USB-C and can send the two mics **split left/right**,
    for two singers.
- **Optional:** a speaker. A wired speaker (or the phone's own) keeps timing scores honest; see "Limits".

Two separate USB mics on one iPhone don't work: an iPhone listens to one input at a time. Two singers need one
device with two channels: left = singer 1, right = singer 2.

## Set up once, at home

1. On the Mac that runs Arkstead, install the Tailscale app and sign in with your own account.
2. On Tailscale's admin page, under **DNS**, turn on **MagicDNS** and **HTTPS Certificates**.
   (That's your account, so Arkstead never does it for you.)
3. In Arkstead on the Mac: **Settings › People**, set an owner passphrase if you haven't yet.
4. **Settings › Local network access › Use Arkstead away from home**: the card ticks off steps 1–3, then
   turn on **Give Arkstead an https address on my Tailscale** and confirm. It shows the address
   (`https://<your-mac>.<your-tailnet>.ts.net`) and a QR code. Turning it on or off is logged in Decisions and
   can be undone there.
5. On the phone: install Tailscale from the App Store and sign in with the same account. Open the address (or
   scan the QR code) and sign in with your owner passphrase. Add it to the Home Screen if you like.

Only devices signed in to your Tailscale can reach the address, and they still sign in to Arkstead (owner
passphrase, a listener PIN or a guest pass). Nothing is opened to the internet. Arkstead treats every request that
comes through Tailscale as another device, never as you at the Mac; things that open windows on the Mac stay
refused from the phone.

## On the night

1. Turn on Tailscale on the phone and open the https address.
2. Open **Karaoke**, plug in the mic (or the interface / wireless receiver), tap **Singer** and pick it.
   Safari asks once for the microphone: allow it.
3. Two singers on one 2-channel device: tap the singer's card and choose **Split** (left = this singer,
   right = a new one).
4. Tap the **full-screen** button. On an iPhone, Karaoke fills the whole screen; turn the phone, or open or close
   the foldable, and it reflows without stopping the song.

If the mic page says **"Microphones need the secure address"**, you opened Arkstead over plain http (for example
`http://<mac>.local` or a `100.x` address). Tap **Open the secure address**.

## Weak signal: take tonight's songs with you

In Karaoke, **⋯ › Take tonight's songs with me**: add the guests' queue, what's queued in the player, a cassette,
or pick songs. The phone keeps a lighter copy of each song (AAC, about 1.2 MB a minute) with its lyrics and
scoring tunes, with a size estimate before it starts. While copying, keep the page open. **Songs on this phone**
removes one; **Remove them all from this phone** clears the lot (they stay at home).

The player always uses the phone's copy first, then streams. Streaming the rest: **Auto** sends the lighter AAC
copy (made on the Mac with ffmpeg) on the away-from-home address or when the phone says it's on mobile data;
**Lighter** always; **As it is** never. Private songs never go to phones.

Keeping songs on the phone needs the https address: browsers only allow it on secure pages.

## Limits

- **One input at a time on iPhone.** Two singers need a 2-channel interface or a split L/R wireless receiver.
  Some iPhone and Safari versions hand web pages only one channel of a USB device; then the singer menu says so
  and only one singer can score from that device.
- **Bluetooth speakers and headphones are late** (often 150–300 ms). The song you hear is late, so timing scores
  drop. Karaoke allows for Bluetooth mics, and each singer has a delay setting (tap the singer's card), but a
  wired speaker or the phone's own speaker is best for scores.
- **Scoring wants the raw mic.** Karaoke asks the browser to turn off echo cancelling, noise suppression and
  automatic gain; a phone may still apply some of it.
- **The phone has to start the mic from a tap.** If a singer's card says "Tap here to start listening", tap it.
- **Kept songs live in the browser.** iOS may clear them if the phone runs low on space or the site isn't used
  for weeks; copy them again before the next trip.
- Your Mac at home has to be on, awake and running Arkstead for anything that isn't kept on the phone.
