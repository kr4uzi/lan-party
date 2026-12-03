# Party portal

A single page for a LAN party: a plan of the room with a **slot** for each seat showing
who is sitting there, a member list, and a chat. The admin draws the room elsewhere
(draw.io, Visio, a photo of a napkin) and uploads the image; slots are dragged onto it.

This folder is self-contained. Nothing outside it is required to build, install or run it.
One option reaches outside: where the repository's live boot is set up
(`440-liveboot-directory.md`), the admin also manages its accounts here.

```
┌─────────────────────────────┬─────────┐
│                             │         │
│          room plan          │ members │
│        (3 rows x 3)         │  (x3)   │
│                             │         │
├─────────────────────────────┴─────────┤
│                  chat                 │
└───────────────────────────────────────┘
```

## Target environment

Restated here so this document stands alone:

- **Ubuntu server, Apache with `mod_php`, `php-sqlite3`, `php-mbstring`.** No composer, no
  build step, no framework. `apt install apache2 php libapache2-mod-php php-sqlite3
  php-mbstring` is the whole dependency list.
- **Served at the web root** of `http://lanparty/`, because the thin clients
  open exactly that URL as their browser homepage.
- **The LAN is `10.10.0.0/24` and `fd10:10::/64`, dual-stack.** dnsmasq runs DHCPv6 *and*
  sends router advertisements with the A bit, so **every client has two IPv6 addresses**:
  a leased one in `fd10:10::100-1ff` and a self-assigned SLAAC one. Windows and Android
  rotate the SLAAC address (RFC 4941 privacy extensions). The server publishes AAAA, so
  browsers usually prefer IPv6. **`REMOTE_ADDR` is therefore not a stable identity** —
  this shapes the whole identification design below.
- **Offline.** The party LAN has no internet during the event. **Nothing may be loaded
  from a CDN**; every byte is served from this folder.
- **Private network, trusted room.** The threat model is "someone at the party being a
  nuisance", not the public internet. Passwords are hashed and queries are parameterised
  because that is cheap and correct, but there is no rate limiting, no TLS requirement
  and no account recovery.

## Install

See `220-portal.md` in the repository root.

## How people are identified

The goal is that nobody has to log in twice and the admin can see who sits where. A
device belongs to a person: whoever registered on it, joined with a code, or signed in
on the welcome page. The portal recognises it:

1. **By a cookie:** the device's own, or a side door's (below). Survives address changes,
   reboots, and the browser switching between IPv4 and IPv6.
2. **Otherwise** → register, join with a code, or sign in (below). The device is then that
   person's: its cookie, its MAC (from the kernel's neighbour table, in `macs`) and its
   address are recorded.
3. **The admin** is always shown at the `server` slot, wherever they actually connected
   from.

**The MAC is not a sign-in.** Anyone on the LAN can see a MAC and copy it, so it only
says whether the device is through (the captive check, the internet: below) and fills in
the name on the welcome page: "Welcome back, alice", with the password once. That page
is what a browser without the cookie sees on a known device: Safari after the captive
window (which has a cookie jar of its own), another browser, a lost cookie. The join code
works there too. Someone copying a MAC gets the device's internet, not the person's
account.

**Not by address:** an address the admin used, or one DHCP later hands to the next
device, would sign that device in as someone else. The addresses still collect in
`slot_addrs`, for the admin's seat menu. A user without a slot who signs in also still
claims a free one that the admin gave their address.

**The side door, `login.php`:** sign in as someone in this browser only. It is for the
admin helping at a guest's seat, best in a private window, which forgets it by itself.
- The device stays its owner's: its MAC and address are not taken.
- The browser's own cookie is set aside (`portal_owner`), and signing out there puts it
  back: the browser is its owner's again. In a private window there is none to put back.
- Its "This is my device" box makes it a normal sign-in instead, for a device that
  changes hands.

**Only an explicit sign-in hands a device over:** registering, the join code, or name and
password. Only these record a MAC; a cookie never does. Another browser on that device,
still holding the previous owner's cookie, keeps working as them, but doesn't take the
device back. A device the admin removed stays captive until someone signs in on it.

**No sign-out otherwise:** a device's own session has none. Everyone always needs to be
signed in, and the side door covers using someone else's device.

**Registering** is done by the guests themselves: a name, a password, a free seat picked on
the room plan (or from the list beside it), and the rules accepted. Until a person has a
seat and has accepted the rules, the portal shows only that step and nothing else. This
also applies to an account the admin made, or one from before registering existed. If
there are no seats, nobody needs one. The admin is exempt: they wrote the rules and sit
at the server slot.

**One person per device:** a browser that is signed in cannot register, and neither can a
device someone already has (by its MAC, checked under the same lock as the seat).
Otherwise one machine could register name after name and take every free seat. Someone
changing their MAC each time still can: the admin clears a seat in its menu, or deletes
the account with `sudo -u www-data php /srv/portal/lib/admin.php delete <name>`.

**A second device** (a phone) is the same person: no second slot and no second member-list
entry. It signs in with the name and password, or more easily with the **join code**
that the first device shows under the member list.
- The code is 8 characters, `XXXX-XXXX` (40 bits), in Crockford's base32: no I, L, O or
  U, any case, and the dash is optional.
- It is an HMAC of the user's id and the current ten-minute window, under a key in
  `data/join.key`. Nothing per code is stored: checking one means recomputing every
  user's code for this window and the previous one, so a code works for 10 to 20 minutes.
- **Not for the admin.** The code is on the screen whenever the admin uses the side door
  at a guest's seat, and whoever reads it would be the admin. Their devices use the
  password.

## Captive portal

With `230-captive-portal.md`, dnsmasq points the operating systems' connectivity checks
(`captive.apple.com`, `connectivitycheck.gstatic.com`, `www.msftconnecttest.com`, ...)
at the server, over IPv4 only, and Apache hands them to `captive.php`:

- **The device's MAC belongs to someone who has finished registering,** or the admin let
  it through, or the WAN mode is `all`: the check gets the answer it expects ("Success",
  a 204, ...), and the device considers the network open.
- **Anything else:** a redirect to `http://lanparty/`, so the device shows the portal in
  its sign-in window. Registering there, or joining with the code, records the MAC. The
  device checks again and closes the window.

**"Seen" is the MAC, not the address or a cookie.**
- The check carries no cookie of ours, because it is for another host name.
- The address it comes from (IPv4) is not the one the browser uses (usually IPv6).
- The MAC is the same for both, and `ip neigh` finds it for either. Phones randomise their
  MAC, but per network, so it stays the same at the party.

**The internet** (`230-captive-portal.md`) follows the same list. The admin panel's
"Internet for" picks the WAN mode:
- `all`: everyone. No sign-in window either: the captive check answers "open" for every
  device, as its internet works anyway. Guests register when they open the portal.
- `register`, the default: devices whose person has finished registering, plus the ones
  the admin let through.
- `explicit`: only the ones the admin let through.

**"Devices…"** in the admin panel lists dnsmasq's leases and every row of `macs`. There
the admin gives a device to a person and lets it through: a console to its owner, a NAS to
themselves. Such a device then passes the captive check as well. It goes back to locked
when someone else signs in on it. Its "internet" column is what the firewall has right
now (`sudo lanparty-captive-ctl list`), with "should be …" where the portal wants
otherwise. To close the internet without cutting anyone off: tick the devices that keep
it first, then change the mode.

**The firewall's set is updated just in time, with no timer:**
- `internet_sync_if_changed()` runs before each API answer, and at the end of every
  request that wrote to the database.
- It computes the list (`lib/admin.php internet`) and compares it with
  `data/internet.state`.
- Only if they differ does it ask the firewall (`sudo lanparty-captive-ctl list`) and
  change what differs, one call each: `add <MAC>` for the new devices, then `open` or
  `close` for the mode, then `remove <MAC>` for the ones that go. In that order a device
  that stays through is never cut off. The list is kept in mode `all` too, so closing
  finds it in place.
- The script writes the firewall's whole state to a file that the firewall includes, so a
  reload of the firewall loads it along with the rules.
- One request at a time does this (`flock` on `data/internet.lock`). Two interleaving
  could leave the older list in the firewall, and nothing would change it again.
- `lib/admin.php firewall` does the same whatever `data/internet.state` says: for the
  first start, or a firewall changed by hand.

## Files

| | |
|---|---|
| `index.php` | identification, then renders the one page |
| `api.php` | JSON over `?do=` — register, join, login, slot CRUD, board upload, send message |
| `events.php` | the SSE stream: messages, presence, slot moves |
| `lib/db.php` | opens SQLite, creates the schema if absent, WAL mode |
| `lib/auth.php` | the rules above, registering, cookies, CSRF |
| `lib/slots.php` | slot queries and the address→slot lookup |
| `lib/captive.php` | MACs, the registration steps, the rules, join codes, the checks' answers, the WAN mode, the admin's devices |
| `captive.php` | answers the connectivity checks (see "Captive portal") |
| `login.php` | the side door: sign in in this browser only |
| `lib/admin.php` | CLI: `create-admin`, `create-user`, `passwd`, `list`, `delete`, `internet`, `firewall` |
| `lib/directory.php` | optional: the live boot's Windows Live accounts (see below) |
| `assets/app.js` | board dragging, `EventSource`, chat. Vanilla, no framework |
| `assets/app.css` | the 4x4 grid |
| `plan.php` | serves the uploaded plan, so the data directory needs no URL; public, for the seat picker |
| `portal.conf` | Apache config |
| `data/` | `portal.sqlite3`, the uploaded plan, `join.key`, `internet.state`. Denied to the web, not in git |

## Windows Live accounts (optional)

Where the repository's live boot is set up (`440-liveboot-directory.md`), the admin panel has
a "Windows Live accounts" section: the accounts of the live boot login in the party's Active
Directory, listed, added, deleted, with a new password, and with two switches: "boot" (may
live-boot, group `winlive-users`) and "admin" (may also manage the golden image,
`winlive-admins`). They have nothing to do with the portal's own users: someone can have
either, both, or both with different passwords.

`lib/directory.php` sends each request as one JSON line to `/run/lanparty-aduser.sock`,
behind which systemd runs a root helper; only the group www-data may connect, and passwords
are in no command line or URL. The helper checks every field again and cannot reach the
domain's built-in accounts (Administrator, Guest, krbtgt).

## Data model

SQLite in WAL mode, so the SSE readers never block the writer. Created on first connect.

```sql
users(id, name UNIQUE, pass_hash, is_admin, created_at, agreed_at)
slots(id, label, x, y, w, h, kind, user_id)     -- kind: 'seat' | 'server'
slot_addrs(slot_id, addr, last_seen)            -- several per slot, see above
devices(id, user_id, token_hash, last_ip, last_seen, side_door)
messages(id, user_id, body, created_at)
presence(user_id PRIMARY KEY, last_seen, last_ip)
board(id=1, image_path, image_w, image_h, updated_at)
macs(mac PRIMARY KEY, user_id, last_ip, last_seen, label, unlocked)  -- people's devices
settings(key PRIMARY KEY, value)                   -- 'rules', 'wan'
```

`slots.x/y/w/h` are **fractions of the image** (0.0-1.0), not pixels, so the board scales
to any window and works on a phone without recomputing anything.

## SSE, and the four ways it breaks

`events.php` is the only non-obvious part of this app. Each trap below has cost someone a
day, so they are called out rather than discovered:

1. **`session_write_close()` before entering the loop.** PHP holds an exclusive lock on
   the session file for the whole request. An SSE handler that keeps the session open
   blocks *every other request from the same browser* — the stream works perfectly and the
   rest of the page hangs forever, which looks like anything but a session lock.
2. **Buffering.** Needs `Content-Type: text/event-stream`, `Cache-Control: no-cache`,
   `X-Accel-Buffering: no`, `@ob_end_flush()`, `ob_implicit_flush(true)`, a `flush()`
   after every event, *and* `SetEnv no-gzip 1` in the Apache config. Miss any one and
   events arrive late, batched, or never.
3. **Time limits.** `set_time_limit(0)`, or the stream dies at 30 seconds.
4. **Worker exhaustion.** One held worker per client (see Install). Each connection
   therefore ends itself after 60 s and lets the browser's `EventSource` reconnect
   automatically; `Last-Event-ID` means nothing is missed across the gap.

Internally the loop wakes every 250 ms, selects rows newer than the last id it sent, and
emits `message`, `presence` and `slot` events on the one stream. That is polling, but
server-side and cheap, and clients see changes immediately.

## Testing without a server

```sh
# PHP's built-in server is single-threaded by default, which would deadlock on the
# first SSE connection. Workers make it usable. PORTAL_DATA keeps the scratch database
# away from a real one.
cd portal
printf 'pw\npw\n' | php lib/admin.php create-admin boss
PHP_CLI_SERVER_WORKERS=8 php -S 127.0.0.1:8080
```

`php -S` honours neither `.htaccess` nor `portal.conf`, so `data/` is readable while you
test and a missing path is answered with `index.php` rather than a 404. Both are fine on
a local scratch database; neither happens under Apache.

Everything arrives from `127.0.0.1`, which has no MAC, so the captive check, the
welcome back and the one-person-per-device rule never match. To test them, put a fake `ip` first in the `PATH` of `php -S`: a script that
prints `<addr> dev lan lladdr <mac> REACHABLE`, where the MAC is read from a file you
change to switch between "devices".

Verified this way on 2026-10-05, against PHP 8.5:

| | |
|---|---|
| chat delivered to two concurrent streams | both, in **379 ms** |
| a request made *while* a stream is open | 200 in **13 ms** — no session-lock stall |
| admin drags a slot | `board` event with the new coordinates on both streams |
| non-admin calls `slot.move` | 403, refused server-side |
| POST without the CSRF header | 403 |
| no cookie and no learned address | 401 on the API, stream and plan; login form at `/` |
| device cookie, address never seen before | identified — the SLAAC case |
| schema bootstrap run three times | idempotent, still exactly one server slot |

Then open two browsers. Things worth checking by hand:

- a message appears in the other window within ~250 ms
- the page stays responsive *while* the stream is open (trap 1)
- pulling the network reconnects by itself, with no gap in the chat (trap 4)
- clearing the cookie on a known device shows "Welcome back" with your name (the MAC)
- keeping the cookie while the address changes still identifies you (rule 1, the SLAAC
  case — simulate by restarting the dev server on a different interface)
- a non-admin cannot move a slot *server-side*, not merely in the UI
