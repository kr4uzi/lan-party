# Network
This document describes how to setup the server's network in a scenario where
internet forwarding (WAN) is desired and there might be multiple adapters to configure.

Uses from `/etc/lanparty/env`: `WAN_MACS`, `LAN_MACS`, `LAN_SPEED`, `BOND_MODE`, `WIFI_MAC`,
`AP_MAC` (see `000-server.md`; `configure.py` writes them).

## Architecture
We use the network interface names to decide what role each NIC serves:
| Name | Role | Bound by |
| --- | --- | --- |
| `partywan0`, `-wan1`, … | wired uplinks, the first preferred | MAC address |
| `partylan0`, `-lan1`, … | party LAN ports | MAC address |
| `partywifi` | wifi as uplink | MAC address |
| `partyap` | wifi as access point | MAC address (a second card; `110-wifi.md`) |
| `partyusb` | tethered phone | driver, no MAC |

We will bond the lan adapters together as this provides the best compromise between reducing network setup
and getting performance benefits (alternatively we could use a software based load balancer to distribute 
file downloads - but only for HTTP and not for Samba aka Windows Filesharing).

## Packages and Requirements
Ubuntu Server (and Debian most likely too) ship almost everything we require, with exception of Wifi capabilities.
```sh run
apt install -y ethtool # for retrieving the physical mac addresses

# apt install nftables chrony systemd-resolved # those packages should be installed by default

# there is currently no dependency on this and it halts the boot
# we do not have the need configure a "wait for any" either
systemctl disable --now systemd-networkd-wait-online.service
systemctl mask systemd-networkd-wait-online.service
```

Ubuntu's initramfs (dracut) starts networkd as well, before the real system, with a copy
of `/etc/systemd/network` taken when the initramfs was last built -- by an update, at
some point. That copy creates the bond, and networkd cannot change a bond that
exists: a new `BOND_MODE` (or LAN port) would never arrive. The server boots from its own
disk and needs no network that early. Ubuntu ships a configuration that leaves it out
(`/usr/lib/dracut/dracut.conf.d/no-network/`), but forgets `dyn-netconf`, which then
fails the build with an error; ours names it too:
```ini file=/etc/dracut.conf.d/10-lanparty-no-network.conf
# no network in the initramfs: networkd starts once, from the root filesystem
omit_dracutmodules+=" net-lib systemd-networkd dyn-netconf "
```

```sh run
if command -v dracut >/dev/null; then
	if lsinitrd -m "/boot/initrd.img-$(uname -r)" | grep -qx 'systemd-networkd\|net-lib'; then
		update-initramfs -u   # a minute or so
	fi
fi
```

```sh verify
# the initramfs brings up no network: networkd starts once, with the current files
if command -v dracut >/dev/null && lsinitrd -m "/boot/initrd.img-$(uname -r)" | grep -x 'systemd-networkd\|net-lib'; then
	echo "networking is in the initramfs"; exit 1
fi
```

Note: We do not use netplan because it lacks some capabilities we require.
The default netplan files need to be disabled (the name depends on how Ubuntu was
installed, e.g. `50-cloud-init.yaml` or `00-installer-config.yaml`):
```sh run
for f in /etc/netplan/*.yaml /etc/netplan/*.yml; do
	[ -e "$f" ] && mv "$f" "$f.disabled"
done
true
```

```sh verify
# networkd does the job netplan used to hand it, and nothing waits for the network
systemctl is-active --quiet systemd-networkd
[ "$(systemctl is-enabled systemd-networkd-wait-online.service 2>/dev/null)" = masked ]
for f in /etc/netplan/*.yaml /etc/netplan/*.yml; do
	if [ -e "$f" ]; then echo "netplan file still active: $f"; exit 1; fi
done
```

## Network Setup
We use two additional (virtual) interfaces (the 10- prefix is reserved for the actual network adapters):
### bond + bridge
`/etc/systemd/network/20-partybond.netdev`

```ini file=/etc/systemd/network/20-partybond.netdev
[NetDev]
Name=partybond
Kind=bond

[Bond]
# balance-tlb spreads outbound traffic by load and needs no switch configuration,
# so it works on the unmanaged switches a party actually has.
Mode=balance-tlb
MIIMonitorSec=1s
```

The mode is `balance-tlb` unless `BOND_MODE` says otherwise. Another mode is a drop-in
next to the netdev, which systemd reads after it (`20-partybond.netdev.d/*.conf`):

| `BOND_MODE` | Switch | Traffic |
| --- | --- | --- |
| `balance-tlb` (default) | any, unmanaged is fine | outbound spread by load, inbound on one port |
| `802.3ad` | managed, LACP set up on these ports | both directions, spread per connection |
| `active-backup` | any | one port at a time, another takes over when it fails |

networkd cannot change the mode of a bond that exists, so a new mode takes effect with
the reboot below.
```sh run
d=/etc/systemd/network/20-partybond.netdev.d
case "${BOND_MODE:-balance-tlb}" in
balance-tlb)   mode= ;;
802.3ad)       mode='Mode=802.3ad\nLACPTransmitRate=fast\nTransmitHashPolicy=layer3+4\n' ;;
active-backup) mode='Mode=active-backup\n' ;;
*) echo "BOND_MODE=$BOND_MODE: balance-tlb, 802.3ad or active-backup"; exit 1 ;;
esac
rm -f "$d/10-mode.conf"
if [ -n "$mode" ]; then
	mkdir -p "$d"
	printf "[Bond]\n$mode" > "$d/10-mode.conf"
fi
rmdir "$d" 2>/dev/null || true
```

`/etc/systemd/network/20-partylan.netdev`

```ini file=/etc/systemd/network/20-partylan.netdev
[NetDev]
Name=partylan
Kind=bridge
```

`/etc/systemd/network/30-lanparty-ports.network` -- every numbered LAN port joins the
bond. Two ports or six, no list to maintain. The `[0-9]` keeps the glob off the bridge.

```ini file=/etc/systemd/network/30-lanparty-ports.network
[Match]
Name=partylan[0-9]*

[Network]
Bond=partybond
```

`/etc/systemd/network/30-partybond.network`

```ini file=/etc/systemd/network/30-partybond.network
[Match]
Name=partybond

[Network]
Bridge=partylan
```

`/etc/systemd/network/40-partylan.network` -- the addresses live here.

```ini file=/etc/systemd/network/40-partylan.network
[Match]
Name=partylan

[Network]
Address=10.10.0.1/24
Address=fd10:10::1/64
IPv6AcceptRA=no
IPv6SendRA=no
ConfigureWithoutCarrier=yes
```

### wan / uplink
Every uplink gets an address by DHCP; the default route with the lowest metric carries the
traffic. When an uplink loses its link (cable pulled, modem off, wifi gone), its route goes
with it and the next one takes over. An upstream that dies behind a working link is not
noticed.

The wired uplinks (`WAN_MACS`, preferred first) get one file each, written below with
their link files: `50-partywan0.network` with metric **100**, `partywan1` **110**, and so
on, up to ten. For example the first:
```ini
[Match]
Name=partywan0

[Network]
DHCP=yes
IPv6AcceptRA=yes

[DHCPv4]
RouteMetric=100
UseDomains=yes

[DHCPv6]
RouteMetric=100

[Link]
# An uplink that is absent, unplugged or unassociated must never hold up boot.
RequiredForOnline=no
```

`50-partywifi.network` -- the same file with `Name=partywifi` and metric **200**, after
every wired uplink.

```ini file=/etc/systemd/network/50-partywifi.network
[Match]
Name=partywifi

[Network]
DHCP=yes
IPv6AcceptRA=yes

[DHCPv4]
RouteMetric=200
UseDomains=yes

[DHCPv6]
RouteMetric=200

[Link]
# An uplink that is absent, unplugged or unassociated must never hold up boot.
RequiredForOnline=no
```

`50-partyusb.network` -- the same file with `Name=partyusb` and metric **300**.

```ini file=/etc/systemd/network/50-partyusb.network
[Match]
Name=partyusb

[Network]
DHCP=yes
IPv6AcceptRA=yes

[DHCPv4]
RouteMetric=300
UseDomains=yes

[DHCPv6]
RouteMetric=300

[Link]
# An uplink that is absent, unplugged or unassociated must never hold up boot.
RequiredForOnline=no
```

A tethered phone has no fixed MAC, so it is named by its driver (Android: `rndis_host`
or `cdc_ncm`, iPhone: `ipheth`):
`/etc/systemd/network/10-partyusb.link`
```ini file=/etc/systemd/network/10-partyusb.link
[Match]
Driver=rndis_host cdc_ncm ipheth

[Link]
Name=partyusb
```

### lan + wlan
`configure.py` lists the cards and writes their MACs into `/etc/lanparty/env` (`WAN_MACS`,
`LAN_MACS`, `WIFI_MAC`, `AP_MAC`). By hand:
```sh
ip link
ethtool -P <interface name>
```

One file per NIC, e.g. `/etc/systemd/network/10-partylan0.link`:
```ini
[Match]
PermanentMACAddress=xx:xx:xx:xx:xx:xx

[Link]
# alternatively: partywan0 if used as wan/uplink
Name=partylan0
AlternativeNamesPolicy=path mac
```
systemd only takes comments on a line of their own; `Name=partylan0 # ...` would be
an invalid name. `AlternativeNamesPolicy` keeps the kernel's own name (e.g. `enp0s6`) as an alternative
name, so `ip link show enp0s6` still finds the port.

Virtual NICs (virtio, Parallels) report no link speed, and `balance-tlb` (like `802.3ad`) refuses a bond
member without one: the bond and the whole LAN stay down. `LAN_SPEED=1G` in the env file
adds `BitsPerSecond=` and `Duplex=` to the LAN ports; leave it empty on real hardware,
whose NICs negotiate their speed.

Written from the env file, one per NIC, and the wired uplinks' network files (any older
`10-party*.link` and `50-partywan*.network` are ours and replaced). An env file from
before several uplinks has `WAN_MAC`, which counts as the one uplink:
```sh run
cd /etc/systemd/network
for f in 10-party*.link 50-partywan*.network; do
	[ "$f" = 10-partyusb.link ] || rm -f "$f"
done
link() { # <file> <mac> <name> [speed]
	printf '[Match]\nPermanentMACAddress=%s\n\n[Link]\nName=%s\nAlternativeNamesPolicy=path mac\n' "$2" "$3" > "$1"
	if [ -n "${4:-}" ]; then
		printf 'BitsPerSecond=%s\nDuplex=full\n' "$4" >> "$1"
	fi
}
wan() { # <n> <mac>: the link file, and the network file with the uplink's route metric
	link "10-partywan$1.link" "$2" "partywan$1"
	m=$((100 + 10 * $1))
	printf '[Match]\nName=partywan%s\n\n[Network]\nDHCP=yes\nIPv6AcceptRA=yes\n\n[DHCPv4]\nRouteMetric=%s\nUseDomains=yes\n\n[DHCPv6]\nRouteMetric=%s\n\n[Link]\n# An uplink that is absent, unplugged or unassociated must never hold up boot.\nRequiredForOnline=no\n' \
		"$1" "$m" "$m" > "50-partywan$1.network"
}
n=0
for mac in ${WAN_MACS:-${WAN_MAC:-}}; do
	[ "$n" -lt 10 ] || { echo "at most ten wired uplinks (metrics 100-190, before the wifi's 200)"; exit 1; }
	wan "$n" "$mac"
	n=$((n + 1))
done
if [ -n "${WIFI_MAC:-}" ]; then
	link 10-partywifi.link "$WIFI_MAC" partywifi
fi
if [ -n "${AP_MAC:-}" ]; then
	link 10-partyap.link "$AP_MAC" partyap
fi
n=0
for mac in $LAN_MACS; do
	link "10-partylan$n.link" "$mac" "partylan$n" "${LAN_SPEED:-}"
	n=$((n + 1))
done
ls -1 10-party*.link 50-partywan*.network 2>/dev/null || true
```

The names are given when a NIC appears, so they take effect on the next boot. A server
set up before several uplinks has `partywan`, which becomes `partywan0`: apply
`120-firewall.md` before this reboot, or its firewall, which only knows `partywan`, shuts
SSH out over the uplink.
```sh manual
reboot
```

```sh verify
# every LAN port is named partylanN and is an active member of the bond
for mac in $LAN_MACS; do
	dev=
	for d in /sys/class/net/partylan[0-9]*; do
		ethtool -P "${d##*/}" 2>/dev/null | grep -qi "$mac" && dev=${d##*/}
	done
	[ -n "$dev" ] || { echo "no partylanN has the MAC $mac"; exit 1; }
	grep -A1 "^Slave Interface: $dev\$" /proc/net/bonding/partybond | grep -q 'MII Status: up' ||
		{ echo "$dev is not an active bond member (no link, or no speed: LAN_SPEED)"; exit 1; }
done
```

```sh verify
# the bond runs in the configured mode
case "${BOND_MODE:-balance-tlb}" in
balance-tlb)   want='transmit load balancing' ;;
802.3ad)       want='IEEE 802.3ad' ;;
active-backup) want='fault-tolerance (active-backup)' ;;
esac
grep -qF "Bonding Mode: $want" /proc/net/bonding/partybond ||
	{ grep '^Bonding Mode' /proc/net/bonding/partybond; exit 1; }
```

```sh verify
# the party LAN is up and carries the server's addresses
ip -br addr show partylan | grep -q '^partylan  *UP .*10\.10\.0\.1/24.*fd10:10::1/64' ||
	{ ip -br addr show partylan; exit 1; }
```

```sh verify
# dnsmasq is the router on the LAN; the server itself must never route via it
if ip route show default dev partylan | grep -q . || ip -6 route show default dev partylan | grep -q .; then
	echo "default route via the LAN:"; ip route show default; exit 1
fi
```

```sh verify
# every wired uplink got its name, in their order
n=0
for mac in ${WAN_MACS:-${WAN_MAC:-}}; do
	ethtool -P "partywan$n" 2>/dev/null | grep -qi "$mac" || { echo "partywan$n is not $mac"; exit 1; }
	n=$((n + 1))
done
```
