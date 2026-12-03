# Server

## Environment
- CPU: 4 Cores 2.5GHz
- Memory: 16 GB
- Storage: 120 GB (> 256GB when doing auto provisioning)
- LAN: Gigabit (ideally multiple adapters, for bonding)
- Internet Access (at least for installation)

Development was done using a ubuntu server 26.04 installation on MacOS on a shared network.

## The repository
The docs are run from a clone of this repository on the server, with its submodules
(`vendor/`; a plain clone leaves them empty):
```sh
git clone --recurse-submodules https://github.com/kr4uzi/lan-party ~/lan-party
```

## Package updates
Where a package reads a drop-in directory, the docs write their settings there and leave
the package's own file as shipped. Two files have none and are written whole:
`/etc/nftables.conf` (`120-firewall.md`) and `/etc/samba/smb.conf` (`300-sharing.md`).
Whenever the package's version of such a file changes, an update stops and asks which one
to keep. Ours, always: the package's new version is put next to it (`.dpkg-dist`,
`.ucf-dist`) for a look. Files we never changed still get the new version.

```ini file=/etc/apt/apt.conf.d/50lanparty-keep-config
// keep config files we changed, take the package's version of the others; never ask
Dpkg::Options { "--force-confdef"; "--force-confold"; };
```

```sh verify
# updates keep the files the docs wrote, without asking
apt-config dump | grep -qi 'Dpkg::Options:: "--force-confold"'
```

## The server description
`/etc/lanparty/env` describes this server (see `README.md`). The easy way to write it:
```sh
sudo ./configure.py            # dialogs like the Ubuntu installer's; run again to change it
./configure.py --features      # the optional parts, from the docs
```
It lists the network cards (bond, uplink, wifi), offers the features the docs declare,
and asks for the values the chosen docs need.

Every doc lists the variables it uses; this block collects them, and `configure.py` takes
names, examples and help from it. A `#` before a name means: left out unless needed.
By hand, write this server's values:

```sh env
# 100-network.md -- `ip link`, `ethtool -P <interface>` for the permanent MACs
WAN_MACS="00:1c:42:df:6f:16"                      # wired uplinks, preferred first: partywan0, 1, ...
LAN_MACS="00:1c:42:e4:d6:10 00:1c:42:69:2b:7a"    # party LAN ports, become partylan0, 1, ...
LAN_SPEED=                                        # 1G only for virtual NICs (VMs)
BOND_MODE=balance-tlb                             # or 802.3ad (managed switch, LACP), active-backup
WIFI_MAC=                                         # wifi card used as uplink (wifi-uplink)
AP_MAC=                                           # wifi card used as access point (wifi-ap)

# 110-wifi.md -- WIFI_COUNTRY with either wifi feature, the AP_ values with wifi-ap
WIFI_COUNTRY=CH                                   # regulatory domain: legal channels and power
AP_SSID=lanparty                                  # the access point's network name
AP_CHANNEL=6                                      # configure.py suggests the quietest one
AP_HW_MODE=g                                      # g: 2.4 GHz (channels 1-13), a: 5 GHz (36 and up)
AP_PASSPHRASE=                                    # 8 to 63 characters

# 210-tls.md, 140-dns-dhcp.md -- the public name with a Let's Encrypt certificate, also the
# party LAN's domain; empty: no HTTPS, and the LAN's domain is home.arpa
PUBLIC_NAME=lan.example.com

# 420-pxe-thinclient.md -- the same for every client; left out: igel-build.sh's default
#PORTAL_URL=http://lanparty/                      # the browser homepage
#IGEL_HOSTNAME=auto                               # auto: igel-<last 6 digits of the MAC>
#SHARE_NAME=games                                 # SMB share mounted at /media/lan
#SHARE_HOST=                                      # empty: the DHCP default gateway
#ROOT_PW=                                         # root password; left out: igelpassword (a placeholder)

# 440-liveboot-directory.md -- the AD domain of the live boot login, e.g. ad.<PUBLIC_NAME>
WIN_LIVEBOOT_AD_DOMAIN=ad.lan.example.com         # logins are name or name@<this domain>
WIN_LIVEBOOT_AD_ADMIN_PASSWORD=                   # the DC's Administrator: upper/lower case, digits, 8+ characters

# 441-liveboot-storage.md -- the images' thin pool: a whole disk (wiped), or a sparse file
WIN_LIVEBOOT_DISK=/dev/sdb                        # a disk, or a file path together with the size
WIN_LIVEBOOT_DISK_SIZE=                           # only for a file, e.g. 200G; empty: a real disk

# 442-liveboot-menu.md -- needs PUBLIC_NAME (210-tls.md) with a valid certificate
WIN_LIVEBOOT_HTTPS_ONLY=                          # yes: no plain-HTTP login (locks out BIOS clients)

# The optional parts: each optional doc declares its features in a "feature" comment
# at its top (README.md, Conditions); ./configure.py --features lists them.
FEATURES="thinclient windows win11"
```

It may hold a passphrase, so only root reads it (`configure.py` writes it that way):
```sh manual
sudo ./configure.py
# or by hand:
mkdir -p /etc/lanparty
nano /etc/lanparty/env
chmod 600 /etc/lanparty/env
```

```sh verify
# the env file has what the network needs; the other docs check their own variables
[ -n "${LAN_MACS:-}" ] || { echo "LAN_MACS is empty in /etc/lanparty/env"; exit 1; }
all="${WAN_MACS:-${WAN_MAC:-}} $LAN_MACS ${WIFI_MAC:-} ${AP_MAC:-}"
for mac in $all; do
	echo "$mac" | grep -qiE '^([0-9a-f]{2}:){5}[0-9a-f]{2}$' || { echo "not a MAC address: $mac"; exit 1; }
done
dup=$(printf '%s\n' $all | tr 'A-F' 'a-f' | sort | uniq -d)
[ -z "$dup" ] || { echo "a MAC has two roles: $dup"; exit 1; }
[ "$(stat -c %a /etc/lanparty/env)" = 600 ] || { echo "/etc/lanparty/env is readable by others"; exit 1; }
```
