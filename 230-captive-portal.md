<!-- requires: feature captive -->
<!-- feature captive: phones and PCs open the portal on joining, until someone registers on them -->
# Captive portal

Like a hotel's network: a device that joins the party LAN shows its "sign in to network"
window with the portal (`220-portal.md`) in it. Once someone has registered on it, with
a name, a password, their seat and the rules accepted, the window closes by itself, and
the device doesn't show it again. A person's second device (a phone) joins with the
code the portal shows on the first one. How it works: `portal/README.md`, "Captive
portal".

Uses from `/etc/lanparty/env`: `FEATURES` (`captive`).

Phase 1, this doc: the sign-in window. Internet still works without registering.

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

- **Registered device:** it gets the answer its check expects.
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

## What to expect

- **iPhone, iPad, Mac, Android:** the sign-in window opens by itself on joining. It
  closes after registering, or after joining with the code.
- **Windows:** a notification "Sign in to network" opens the portal in the browser.
- **Firefox:** a bar "You must log in to this network" (its own check, left switched on).
- **Without internet at the party:** Android's second check, over HTTPS to Google, still
  fails. Android may then say "connected, no internet" and keep using mobile data for the
  internet, which is fine.
- **The admin helping at a guest's seat** signs in at `http://lanparty/login.php` in a
  private window. That leaves the device to its owner (`portal/README.md`, "The side
  door").
- **Phones use a random MAC per wifi network.** The MAC stays the same for that network,
  unless the phone is set to rotate it (iOS "Rotating", Android "per connection"). Such a
  phone needs to join again after each change.
