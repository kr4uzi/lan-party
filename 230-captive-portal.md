<!-- requires: feature captive -->
<!-- feature captive: phones and PCs open the portal on joining, and get internet once someone registers on them -->
# Captive portal

Like a hotel's network: a device that joins the party LAN shows its "sign in to network"
window with the portal (`220-portal.md`) in it. Once someone has registered on it, with
a name, a password, their seat and the rules accepted, the window closes by itself, and
the device doesn't show it again. A person's second device (a phone) joins with the
code the portal shows on the first one. How it works: `portal/README.md`, "Captive
portal".

Uses from `/etc/lanparty/env`: `FEATURES` (`captive`).

The internet can be closed to unregistered devices as well ("Internet" below). The admin
chooses who gets it in the portal's admin panel, and can let through devices without a
browser (a console, a NAS) by hand. In WAN mode `all` (internet for everyone) there is no
sign-in window: the portal is then only what guests open themselves.

## DNS: the connectivity checks come to us

Every operating system checks a well-known URL over plain HTTP when it joins a network.
The right answer means the network is open. A redirect means there is a portal, and the
device then shows the redirect's target in its sign-in window. dnsmasq points these names
at the server, `captive.php` answers them, and other names are left alone.

Only IPv4: `local=` answers the other record types (AAAA, HTTPS) with "no data". Otherwise
dnsmasq would pass those queries upstream, and a device could reach the real server over
IPv6, see an open network and never show the portal. IPv4 also gives the server a stable
address to find the device's MAC by.

`/etc/dnsmasq.d/lanparty-captive.conf`
```ini file=/etc/dnsmasq.d/lanparty-captive.conf
# Apple (iOS, macOS)
host-record=captive.apple.com,10.10.0.1
local=/captive.apple.com/
# Android, ChromeOS
host-record=connectivitycheck.gstatic.com,10.10.0.1
local=/connectivitycheck.gstatic.com/
host-record=connectivitycheck.android.com,10.10.0.1
local=/connectivitycheck.android.com/
host-record=clients3.google.com,10.10.0.1
local=/clients3.google.com/
# Windows
host-record=www.msftconnecttest.com,10.10.0.1
local=/www.msftconnecttest.com/
host-record=www.msftncsi.com,10.10.0.1
local=/www.msftncsi.com/
# Firefox
host-record=detectportal.firefox.com,10.10.0.1
local=/detectportal.firefox.com/
# Linux: NetworkManager on Ubuntu and on GNOME
host-record=connectivity-check.ubuntu.com,10.10.0.1
local=/connectivity-check.ubuntu.com/
host-record=nmcheck.gnome.org,10.10.0.1
local=/nmcheck.gnome.org/
```

```sh run
apt install -y bind9-dnsutils   # dig, for the check below
systemctl restart dnsmasq
```

```sh verify
# the connectivity checks' names point at this server, over IPv4 only
for n in captive.apple.com connectivitycheck.gstatic.com www.msftconnecttest.com detectportal.firefox.com; do
	[ "$(dig +short A "$n" @127.0.0.1)" = 10.10.0.1 ] || { echo "$n does not resolve to 10.10.0.1"; exit 1; }
	[ -z "$(dig +short AAAA "$n" @127.0.0.1)" ] || { echo "$n has an AAAA answer: the check would bypass the portal"; exit 1; }
done
```

## Apache: answer them

Requests for the names above, whatever the path, go to `captive.php`.

- **Registered device, or one the admin let through:** it gets the answer its check expects.
- **Any other device:** it gets a redirect to `http://lanparty/`.

`/etc/apache2/sites-available/lanparty-captive.conf`
```apache file=/etc/apache2/sites-available/lanparty-captive.conf
<VirtualHost *:80>
    ServerName captive.apple.com
    ServerAlias connectivitycheck.gstatic.com connectivitycheck.android.com clients3.google.com
    ServerAlias www.msftconnecttest.com www.msftncsi.com detectportal.firefox.com
    ServerAlias connectivity-check.ubuntu.com nmcheck.gnome.org

    # through Alias / (portal.conf) to /srv/portal/captive.php
    RewriteEngine On
    RewriteRule ^ /captive.php [PT,L]
</VirtualHost>
```

```sh run
a2enmod rewrite
a2ensite lanparty-captive
apache2ctl configtest
systemctl reload apache2
```

```sh verify
# a device nobody registered on (here: the server itself) is sent to the portal, except in WAN mode all
[ "$(runuser -u www-data -- php /srv/portal/lib/admin.php internet | sed -n 1p)" != all ] || exit 0
loc=$(curl -s -o /dev/null -w '%{redirect_url}' --max-time 5 -H 'Host: captive.apple.com' http://127.0.0.1/hotspot-detect.html)
[ "$loc" = http://lanparty/ ] || { echo "captive.apple.com is not redirected to the portal (got '$loc')"; exit 1; }
```

## Internet: only for devices that are through

The admin panel's "Internet for" decides who reaches the internet through the server:

| mode | the internet for |
|---|---|
| `all` | everyone, registered or not; no sign-in window |
| `register` (the default) | devices someone registered on, and those the admin lets through |
| `explicit` | only devices the admin lets through |

"Devices…" in the admin panel lists everything on the LAN (dnsmasq's leases) and every
device someone has. There the admin gives a device to a person and lets it through.

Only the way out is closed. DHCP, DNS, the portal, PXE, the shares and the game servers on
the server stay open to every device. A PXE client is unregistered by definition, and
guests' machines on the same switch reach each other directly anyway. The firewall
matches the device's MAC, so it doesn't matter which IPv6 address the device uses at the
moment.

A table of its own, `inet captive`. Its chain runs before the one in `120-firewall.md`
and drops what comes from a gated LAN interface, goes to an uplink, and isn't from a
device that is through. The rule looks at every packet, so a device on the list passes
whatever else changes, and a device taken off it stops at once, running downloads too.
The two sets:
- `gated`: the LAN interface (closed), or nothing (open: WAN mode `all`).
- `through`: the MACs that are through. Kept in mode `all` as well, so that closing again
  leaves the same devices online.

While the firewall runs, `lanparty-captive-ctl` changes one thing at a time in them. For a
start or reload, the whole state is in a file of its own,
`/var/lib/lanparty-captive/sets.nft`, which the script rewrites after every change and the
table includes. A start or reload therefore loads the current list in the same transaction
as the rules, with no moment of empty sets. Until the first change there is no such file,
and the LAN is closed with nobody through.

`/etc/nftables.d/lanparty-captive.nft`
```nft file=/etc/nftables.d/lanparty-captive.nft
# 230-captive-portal.md: lanparty-captive-ctl changes both sets for the portal
table inet captive {
	set gated { type ifname; elements = { "partylan" }; }   # empty: open, WAN mode "all"
	set through { type ether_addr; }                        # the devices that are through
	chain forward {
		type filter hook forward priority filter - 10; policy accept;
		iifname @gated oifname $UPLINKS ether saddr != @through drop
	}
}
# the current state, written by lanparty-captive-ctl (none yet: the defaults above)
include "/var/lib/lanparty-captive/*.nft"
```

The script knows nothing about the portal, only MACs. Each command is one change; it
prints it and writes the file. The portal (as `www-data`, through sudo) compares its list
with `list` and calls `add` and `remove` for the differences, `open` and `close` for the
mode, in an order that never cuts off a device that stays through: the new ones first, then
the gate, then the ones that go.
`/usr/local/sbin/lanparty-captive-ctl`
```sh file=/usr/local/sbin/lanparty-captive-ctl mode=0755
#!/bin/sh
# The captive portal's sets in the firewall (230-captive-portal.md).
#   lanparty-captive-ctl add <MAC>      the device reaches the internet
#   lanparty-captive-ctl remove <MAC>   it no longer does
#   lanparty-captive-ctl open           every device does (WAN mode "all"); the list stays
#   lanparty-captive-ctl close          only the listed devices do
#   lanparty-captive-ctl list           "open" or "closed", then the listed MACs
# After each change the whole state goes to the file the table includes. A full reload,
# rules and state from the file, is `systemctl reload nftables`.
set -eu
export LC_ALL=C
dir=/var/lib/lanparty-captive
x='[0-9a-f][0-9a-f]'
usage() { echo "usage: lanparty-captive-ctl add <MAC> | remove <MAC> | open | close | list" >&2; exit 2; }
macs() { nft list set inet captive through | grep -oE '([0-9a-f]{2}:){5}[0-9a-f]{2}' | sort -u; }
gate() { if nft list set inet captive gated | grep -q '"partylan"'; then echo closed; else echo open; fi; }

case "$#:${1:-}" in
	1:list) gate; macs; exit 0 ;;
	1:open) change='destroy element inet captive gated { "partylan" }' ;;
	1:close) change='add element inet captive gated { "partylan" }' ;;
	2:add | 2:remove)
		# exactly one MAC, lower case: nothing else reaches nft
		case "$2" in $x:$x:$x:$x:$x:$x) ;; *) usage ;; esac
		[ "$1" = add ] && verb=add || verb=destroy
		change="$verb element inet captive through { $2 }" ;;
	*) usage ;;
esac

mkdir -p "$dir"
exec 9> "$dir/.lock"
flock 9                 # one change and its file at a time
nft "$change"
echo "$change"

# the whole state, for the next start or reload
file=$(mktemp "$dir/.sets.XXXXXX")
trap 'rm -f "$file"' EXIT
{
	echo "# written by lanparty-captive-ctl"
	[ "$(gate)" = closed ] || echo 'delete element inet captive gated { "partylan" }'
	macs | sed 's/.*/add element inet captive through { & }/'
} > "$file"
chmod 0644 "$file"
mv "$file" "$dir/sets.nft"
```

The portal may run exactly these, and nothing else (the script checks the MAC):
`/etc/sudoers.d/lanparty-captive`
```text file=/etc/sudoers.d/lanparty-captive mode=0440
www-data ALL=(root) NOPASSWD: /usr/local/sbin/lanparty-captive-ctl list, /usr/local/sbin/lanparty-captive-ctl open, /usr/local/sbin/lanparty-captive-ctl close, /usr/local/sbin/lanparty-captive-ctl add *, /usr/local/sbin/lanparty-captive-ctl remove *
```

The portal changes the firewall when its list changes: there is no timer. `admin.php
firewall` brings the firewall to the portal's list in one go, here for the start.

```sh run
visudo -cf /etc/sudoers.d/lanparty-captive
nft -c -f /etc/nftables.conf
systemctl restart nftables      # loads the table, with the last state if there is one
runuser -u www-data -- php /srv/portal/lib/admin.php firewall
```

```sh verify
# the firewall has what the portal says: open in WAN mode all, and exactly the devices that are through
state=$(runuser -u www-data -- php /srv/portal/lib/admin.php internet)
mode=$(printf '%s\n' "$state" | sed -n 1p)
want=$(printf '%s\n' "$state" | sed 1d | sort)
have=$(lanparty-captive-ctl list)
[ "$want" = "$(printf '%s\n' "$have" | sed 1d | sort)" ] ||
	{ echo "the firewall's devices differ from the portal's: admin.php firewall"; exit 1; }
gate=$(printf '%s\n' "$have" | sed -n 1p)
[ "$mode" = all ] && expect=open || expect=closed
[ "$gate" = "$expect" ] || { echo "mode $mode, but the LAN is $gate: admin.php firewall"; exit 1; }
```

```sh verify
# a reload brings back the same state: the file has what the firewall has
f=/var/lib/lanparty-captive/sets.nft
[ -f "$f" ] || { echo "no $f yet: admin.php firewall"; exit 1; }
grep -q '^delete element inet captive gated' "$f" && want=open || want=closed
want="$want $(grep -oE '([0-9a-f]{2}:){5}[0-9a-f]{2}' "$f" | sort | tr '\n' ' ')"
have=$(lanparty-captive-ctl list); have="$(printf '%s\n' "$have" | sed -n 1p) $(printf '%s\n' "$have" | sed 1d | sort | tr '\n' ' ')"
[ "$want" = "$have" ] || { echo "$f differs from the firewall"; exit 1; }
```

```sh verify
# the portal may run these, and nothing else
for cmd in list open close "add 02:00:00:00:00:01" "remove 02:00:00:00:00:01"; do
	sudo -u www-data sudo -n -l /usr/local/sbin/lanparty-captive-ctl $cmd >/dev/null ||
		{ echo "www-data may not run lanparty-captive-ctl $cmd"; exit 1; }
done
! sudo -u www-data sudo -n -l /usr/local/sbin/lanparty-captive-ctl other >/dev/null 2>&1 ||
	{ echo "www-data may run lanparty-captive-ctl with any command"; exit 1; }
```

```sh verify
# the script takes exactly one lower-case MAC, nothing else
for bad in "add" "add 02:00:00:00:00:0G" "add 02:00:00:00:00:01 x" "remove 02-00-00-00-00-01" "add 02:00:00:00:00:01;id"; do
	! lanparty-captive-ctl $bad >/dev/null 2>&1 || { echo "lanparty-captive-ctl accepts: $bad"; exit 1; }
done
```

## What to expect

- **iPhone, iPad, Mac, Android:** the sign-in window opens by itself on joining (not in
  WAN mode `all`). It
  closes after registering, or after joining with the code.
- **Windows:** a notification "Sign in to network" opens the portal in the browser.
- **Firefox:** a bar "You must log in to this network" (its own check, left switched on).
- **Without internet at the party:** Android's second check, over HTTPS to Google, still
  fails. Android may then say "connected, no internet" and keep using mobile data for the
  internet, which is fine.
- **Unregistered devices in mode `register` or `explicit`:** LAN yes, internet no. In
  `explicit`, a registered device's sign-in window closes, but it stays offline until the
  admin lets it through.
- **Reloading the firewall** (`systemctl reload nftables`, or `nft -f /etc/nftables.conf`
  by hand) keeps the list and running downloads: the sets come from the file, in
  the same transaction as the rules.
- **Removing a device, or a stricter mode,** stops its running connections as well, not
  only new ones: the rule looks at every packet. Devices that stay through notice nothing.
- **Closing the internet** (from `all` to `explicit`, say): first tick "let through" for
  the devices that keep it, and save each, then change the mode. They stay online
  throughout. The other way round, they are offline until their tick is saved. A device
  that joined in mode `all` saw no sign-in window and doesn't check again by itself: it
  shows the portal when it next joins the network.
- **The admin helping at a guest's seat** signs in at `http://lanparty/login.php` in a
  private window. That leaves the device to its owner (`portal/README.md`, "The side
  door").
- **Safari after the sign-in window** (or any other browser on the device) says "Welcome
  back" with the person's name and asks for the password once: the window's cookies are
  its own, and the MAC alone signs nobody in.
- **Phones use a random MAC per wifi network.** The MAC stays the same for that network,
  unless the phone is set to rotate it (iOS "Rotating", Android "per connection"). Such a
  phone needs to join again after each change.
- **A copied MAC** gets that device's way through: the captive check and the internet.
  Every MAC-based portal has that. It doesn't get the person's account.
