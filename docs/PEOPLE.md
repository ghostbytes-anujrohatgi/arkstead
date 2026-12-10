# People: owner, listeners and guests

Arkstead runs on one Mac. Other people in the house, or guests, can listen from their own phone or laptop over the
local network, each on their own stream, with a smaller app that can't change anything.

| Who | Signs in with | Can |
|---|---|---|
| Owner on the Mac | nothing (as always) | everything |
| Owner elsewhere | the owner passphrase | everything |
| Listener | their name + a PIN (4–8 digits) | browse, search and play music; their own likes, dislikes, tired marks and plays |
| Guest | a pass: QR code or link (tonight, a weekend or a week) | browse, search and play music; read-only |

## How it's enforced
- `people.py` keeps people, passes and sessions in `people.db` (next to Arkstead's other data). PINs, the passphrase
  and session cookies are stored as salted scrypt hashes or SHA-256 digests. A pass's link is kept so its QR code can be
  shown again while it's live.
- Every request from another device carries the `ark_s` cookie (HttpOnly, SameSite=Lax). `H._who()` in `server.py`
  decides who's asking; requests from the Mac itself are the owner, unchanged.
- Listeners and guests reach only the routes in `PEOPLE_GET` / `PEOPLE_POST`. Everything else answers 403, whatever
  the page shows. Nobody signed in gets only the sign-in page (`ui/signin.html`) and 401 for the API.
- Private (NSFW) items are filtered on the server for guests always, and for listeners unless the owner allows it:
  search, library, albums, playlists, covers, `/api/play`, lyrics and the listening history.
- Five wrong PINs or passphrases in ten minutes lock that device and that person out for ten minutes.
- Turning on Settings › Local network access needs an owner passphrase first.
- Settings › People: add, rename or remove listeners, give a new PIN, allow private items or a plugin, make and take
  back guest passes. Each asks first, is written to the Audit log and to Decisions, and can be undone. Removing a
  listener or taking back a pass ends their sessions at once.

## Testing
`ARKSTEAD_PEOPLE_TEST=1` makes the Mac itself count as another device (sign in as the owner with the passphrase), so
the sign-in page and the reduced app can be tried on a scratch archive. Never set it on a live system.
