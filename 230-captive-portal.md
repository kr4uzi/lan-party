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
browser (a console, a NAS) by hand.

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
# a device nobody registered on (here: the server itself) is sent to the portal
loc=$(curl -s -o /dev/null -w '%{redirect_url}' --max-time 5 -H 'Host: captive.apple.com' http://127.0.0.1/hotspot-detect.html)
[ "$loc" = http://lanparty/ ] || { echo "captive.apple.com is not redirected to the portal (got '$loc')"; exit 1; }
```

## Internet: only for devices that are through

The admin panel's "Internet for" decides who reaches the internet through the server:

| mode | the internet for |
|---|---|
| `all` | everyone, registered or not |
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
device that is through. The two sets are the portal's:
- `gated`: the LAN interface, or nothing in mode `all`.
- `through`: the MACs that are through.

Until the portal has filled them, the LAN is gated with nobody through.

`/etc/nftables.d/lanparty-captive.nft`
```nft file=/etc/nftables.d/lanparty-captive.nft
# 230-captive-portal.md: lanparty-captive-sync fills both sets from the portal
table inet captive {
	set gated { type ifname; elements = { "partylan" }; }   # empty: WAN mode "all"
	set through { type ether_addr; }                        # the devices that are through
	chain forward {
		type filter hook forward priority filter - 10; policy accept;
		iifname @gated oifname $UPLINKS ether saddr != @through drop
	}
}
```

The sync takes no arguments, so nothing from the web reaches it. It asks the portal (as
`www-data`, the database's owner) and replaces both sets in one transaction.
`/usr/local/sbin/lanparty-captive-sync`
```sh file=/usr/local/sbin/lanparty-captive-sync mode=0755
#!/bin/sh
# The firewall's view of the captive portal (230-captive-portal.md). Run by the portal
# (sudo) when who reaches the internet changes, and by nftables after it (re)loads.
set -eu
state=$(runuser -u www-data -- php /srv/portal/lib/admin.php internet)
mode=$(printf '%s\n' "$state" | sed -n 1p)
macs=$(printf '%s\n' "$state" | sed 1d | grep -E '^[0-9a-f]{2}(:[0-9a-f]{2}){5}$' | paste -sd, -) || true
{
	echo "flush set inet captive gated"
	echo "flush set inet captive through"
	[ "$mode" = all ] || echo 'add element inet captive gated { "partylan" }'
	[ -z "$macs" ] || echo "add element inet captive through { $macs }"
} | nft -f -
```

The portal may run exactly that, with no arguments (`""`), and nothing else:
`/etc/sudoers.d/lanparty-captive`
```text file=/etc/sudoers.d/lanparty-captive mode=0440
www-data ALL=(root) NOPASSWD: /usr/local/sbin/lanparty-captive-sync ""
```

A start or reload of nftables (`120-firewall.md`) flushes the ruleset, sets included, so it
syncs right after. The portal itself syncs only when something changes: there is no timer.
`/etc/systemd/system/nftables.service.d/lanparty-captive.conf`
```ini file=/etc/systemd/system/nftables.service.d/lanparty-captive.conf
[Service]
ExecStartPost=-/usr/local/sbin/lanparty-captive-sync
ExecReload=-/usr/local/sbin/lanparty-captive-sync
```

```sh run
visudo -cf /etc/sudoers.d/lanparty-captive
nft -c -f /etc/nftables.conf
systemctl daemon-reload
systemctl restart nftables      # loads the table, then syncs it
```

```sh verify
# the firewall has what the portal says: the gate as the WAN mode wants, and exactly the devices that are through
state=$(runuser -u www-data -- php /srv/portal/lib/admin.php internet)
mode=$(printf '%s\n' "$state" | sed -n 1p)
want=$(printf '%s\n' "$state" | sed 1d | sort)
have=$(nft list set inet captive through | grep -oE '([0-9a-f]{2}:){5}[0-9a-f]{2}' | sort)
[ "$want" = "$have" ] || { echo "the firewall's devices differ from the portal's: lanparty-captive-sync"; exit 1; }
if [ "$mode" = all ]; then
	! nft list set inet captive gated | grep -q '"partylan"' || { echo "mode all, but the LAN is gated"; exit 1; }
else
	nft list set inet captive gated | grep -q '"partylan"' || { echo "mode $mode, but the LAN is not gated"; exit 1; }
fi
```

```sh verify
# the portal may run the sync, and only that
sudo -u www-data sudo -n -l /usr/local/sbin/lanparty-captive-sync >/dev/null ||
	{ echo "www-data may not run lanparty-captive-sync"; exit 1; }
```

## What to expect

- **iPhone, iPad, Mac, Android:** the sign-in window opens by itself on joining. It
  closes after registering, or after joining with the code.
- **Windows:** a notification "Sign in to network" opens the portal in the browser.
- **Firefox:** a bar "You must log in to this network" (its own check, left switched on).
- **Without internet at the party:** Android's second check, over HTTPS to Google, still
  fails. Android may then say "connected, no internet" and keep using mobile data for the
  internet, which is fine.
- **Unregistered devices in mode `register` or `explicit`:** LAN yes, internet no. In
  `explicit`, a registered device's sign-in window closes, but it stays offline until the
  admin lets it through.
- **Loading the firewall by hand** (`nft -f /etc/nftables.conf`) empties the sets: run
  `lanparty-captive-sync` after it, or use `systemctl reload nftables`, which does.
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
