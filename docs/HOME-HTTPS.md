# Secure address at home (https on your Wi-Fi)

Browsers only give a web page microphones, passkeys and offline storage on `https://` or on `localhost`. Phones open
Arkstead over the home network on plain `http://`, so karaoke mics on phones, passkey sign-in and saving songs for
offline don't work there.

Settings › Local network access › **Secure address at home** fixes that: Arkstead gets a real certificate from
Let's Encrypt on a name you own (for example `music.example.com`), and serves https on your Wi-Fi with it. Every phone
already trusts Let's Encrypt, so guests install nothing. The name points at the Mac's home-network address, so it only
works at home. That's intended: nothing is opened to the internet.

## What you need

1. **A domain you own**, whose DNS is at a provider lego supports. Cloudflare is the easiest (free DNS, and Arkstead
   sets the name's address by itself). You use one name just for Arkstead, such as `music.example.com`.
2. **An API token for that DNS provider, limited to that one domain's DNS.**
   - Cloudflare: My Profile › API Tokens › Create Token › “Edit zone DNS”. Add the permission Zone › Zone › Read, and
     under Zone Resources pick only your domain.
   - Others: the card shows where to make one. Give it DNS edit rights for that domain only.
3. **Network access turned on**, with an owner passphrase (Settings › People).

Type the name and the token into the card yourself. The token goes only into Arkstead's data folder on the Mac
(`homehttps/secret.json`, readable only by your user) and to your DNS provider. It never goes into the repository or a log.

## What happens (each step gets a ✓)

| Step | What Arkstead does |
|---|---|
| Name and provider | keeps the name and which provider |
| Token saved | stores the token (mode 600); for Cloudflare, checks that it can see the domain |
| The name points to this Mac | sets the name's A record to the Mac's home address through the provider's API (Cloudflare), or asks you to add it by hand once |
| Test certificate | asks Let's Encrypt **staging** for a certificate first, so a wrong token or DNS problem never counts against the real service's limits |
| Real certificate | asks Let's Encrypt for the real one (DNS-01 challenge: a TXT record, so no port is opened to the internet) |
| Secure address open | serves https on port 443 (macOS lets apps use it without admin rights), or 8443 if 443 is taken |
| Phones on this Wi-Fi can find it | asks your router's DNS for the name and checks it answers with the Mac's address |

The work runs as a task on Running now. It's logged in Decisions: **Undo** there, or **Turn off…** on the card, deletes
the token and the certificates, closes https and puts the DNS record back as it was (or removes the one Arkstead made).

The certificate tool is the open-source [lego](https://go-acme.github.io/lego/). Arkstead installs it with Homebrew if
it isn't there.

## Keeping it working

- **Renewal**: every five minutes a background check looks at the certificate. When a third of its life is left
  (30 days for Let's Encrypt's usual 90-day certificates) it renews, as a task on Running now. Phones keep their
  connection; new ones get the new certificate. If renewal fails, Needs you shows a card with **Try again**; the old
  certificate still works until its date.
- **The Mac's home address changes**: with Cloudflare the A record follows by itself. With other providers Needs you
  says the new address to set, with **Check again**. Better: give the Mac a fixed address in the router (a DHCP
  reservation).
- **Routers that hide home addresses in DNS** ("DNS rebinding protection"): the last step notices when the public DNS
  has the record but the router doesn't pass it on. The card explains the router setting: add the name to the
  rebinding exceptions, or add a local DNS entry ("host override") pointing the name at the Mac. Then **Check again**.

## Where it's used

Once it's on, Arkstead prefers the secure address for links other devices open: the QR code in Local network access,
guest pass QR codes, the karaoke join QR and the TV's phone link. A phone that opens the name on plain http is sent on
to https. On plain http, karaoke's **Singer** button, adding a passkey and the sign-in page say **Use the secure address** and link
there. With both this and "Use Arkstead away from home" (Tailscale) on, links prefer this one: everyone at home reaches it.

The https listener is the same app with the same rules as the plain one (see [PEOPLE.md](PEOPLE.md)): the owner signs
in with the passphrase, listeners with their PIN, guests with a pass; Mac-only actions stay refused; cookies get
`Secure`.

## Code

- `homehttps.py`: settings, the token file, provider list, A record (Cloudflare API), lego runs, DNS checks, renewal,
  turning off.
- `server.py`: `_SecureServer` (TLS handshake in the request's own thread), `home_https_apply()`,
  `/api/home-https` (GET status, POST setup / retry / renew-now / port / off), the `home-https` and
  `home-https-renew` tasks, Needs you cards, Decisions undo. `H._https()` and `H._req_host()` are the shared "is this
  request secure / which name did it ask for" helpers.
- `ui/index.html`: the card. `ME.secure_url` (from `_secure_url()` in `server.py`: the home address first, else the
  Tailscale one) drives the "Use the secure address" links: karaoke's mic menu (`ark.mic.where()` / `goSecure()` in
  `ui/plugin-kit.js`), adding a passkey in Settings › People, and `ui/signin.html`.

## Testing without real DNS

`ARKSTEAD_HOMEHTTPS_TEST=1` swaps the outside world for test servers (never set it on a live system):

| Variable | Instead of |
|---|---|
| `ARKSTEAD_HH_ACME`, `ARKSTEAD_HH_ACME_CA` | Let's Encrypt: a [Pebble](https://github.com/letsencrypt/pebble) test CA and its root |
| `ARKSTEAD_HH_CF_BASE` | Cloudflare's API: a stand-in that keeps records in memory |
| `ARKSTEAD_HH_PUBLIC_DNS`, `ARKSTEAD_HH_HOME_DNS` | the public DNS and the router, as `host:port` DNS servers |
| `ARKSTEAD_HH_LEGO_RESOLVER` | the DNS lego checks while it waits for the TXT record |
| `ARKSTEAD_HH_IP` | the Mac's home address |
| `ARKSTEAD_HH_PORT` | port 443 for the https listener |

Test names may end in `.test`. The test stand-ins (Pebble, the fake Cloudflare API with a small DNS server) live
outside the repository.
