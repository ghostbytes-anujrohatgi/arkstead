# People: owner, listeners and guests

Arkstead runs on one Mac. Other people in the house, or guests, can listen from their own phone or laptop over the
local network, each on their own stream, with a smaller app that can't change anything.

| Who | Signs in with | Can |
|---|---|---|
| Owner on the Mac | nothing (as always) | everything |
| Owner elsewhere | the owner passphrase, or a passkey | everything |
| Listener | their name + a PIN (4–8 digits), or a passkey | browse, search and play music; their own likes, dislikes, tired marks and plays |
| Guest | a pass: QR code or link (tonight, a weekend or a week), or a passkey saved while the pass is live | browse, search and play music; read-only |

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
- The secure address at home (`https://`, see [HOME-HTTPS.md](HOME-HTTPS.md)) is the same app on a second listener,
  with the same rules: owner passphrase, listener PIN or guest pass, and the Mac-only actions stay refused. On https
  the `ark_s` cookie also gets `Secure`. Guest pass QR codes, the karaoke join QR and "open on your phone" links use the
  secure address once it's set up, because phones only allow microphones and passkeys there. A phone that opens the
  name on plain http is sent on to https; the sign-in page, adding a passkey and karaoke's Singer button offer "Use the secure address".
- Settings › People: add, rename or remove listeners, give a new PIN, allow private items or a plugin, make and take
  back guest passes. Each asks first, is written to the Audit log and to Decisions, and can be undone. Removing a
  listener or taking back a pass ends their sessions at once.

## Passkeys
Anyone signed in on another device can add a passkey there (Face ID, Touch ID or the device's code) and next time
tap **Sign in with a passkey** on the sign-in page: no name to pick, no passphrase or PIN to type.

- **Owner:** Settings › People › You (owner) › *Add a passkey…*, from the device that will use it, signed in as the
  owner. The passphrase stays as the fallback, and turning network access on still needs it.
- **Listeners:** sign in with the PIN once, then *Add a passkey on this device…* on their Home page.
- **Guests:** after opening the pass link, *Add a passkey on this device…* on their Home page. It works only while the
  pass does: when the pass runs out or is taken back, its passkeys stop working at once.
- Settings › People lists every passkey under its person or pass (name, added, last used) with *Remove…*. Listeners and
  guests can remove their own on their Home page. Adding and removing are in the Audit log and in Decisions (undoable).
  Removing a passkey here doesn't delete it from the device's passwords list; Arkstead just stops accepting it.

How it works:
- Browsers allow passkeys only on a secure address: **https**, or `localhost` on the Mac itself. On a plain-http
  network address the buttons are hidden and the page says "Passkeys need the secure address (https)". Bare IP
  addresses can't have passkeys at all.
- A passkey belongs to the host name it was added on (its RP ID: the address's host name, without the port). It is
  only offered and accepted on that host. Behind an https front on the Mac itself, the host name comes from
  `X-Forwarded-Host`.
- `webauthn.py` checks everything with the Python standard library: a small CBOR reader for attestation objects and
  COSE keys, ES256 (P-256 ECDSA) and RS256 signatures. Attestation is "none" (we don't ask which make of device it is).
  Every registration and sign-in checks the origin, the RP ID hash, a single-use challenge (kept on the server for two
  minutes), the user-present and user-verified flags, and the signature counter when the device keeps one.
- Passkeys are discoverable (resident) credentials, one per person per device. `people.db` keeps only the public key,
  the counter, the host, who it belongs to (owner, listener or guest pass), its name, and when it was added and last
  used.
- Wrong passkey sign-ins count toward the same five-tries lock-out as wrong PINs and passphrases, for that device and
  that person. A passkey sign-in makes the same session as the other ways (owner 30 days, listener 90, guest until the
  pass ends) and shows in Signed in lately.
- Tests: `python3 -m unittest discover -s tests` (checks against keys and signatures made by `openssl`).

## Testing
`ARKSTEAD_PEOPLE_TEST=1` makes the Mac itself count as another device (sign in as the owner with the passphrase), so
the sign-in page and the reduced app can be tried on a scratch archive. Never set it on a live system.
