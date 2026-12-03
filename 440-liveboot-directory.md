<!-- requires: feature liveboot -->
<!-- feature liveboot needs windows: Windows live boot over iSCSI, login against a Samba AD -->
# Directory: Samba AD DC for the Windows Live login

> **Tested on the test VM, not on a real server yet** (2026-12-01): this doc applied with
> `apply.py`, the container built and provisioned, a user logged in to the boot service.

The accounts behind the Windows Live login (`442-liveboot-menu.md`): a Samba Active
Directory domain controller on the party server, so one account works for
the boot menu and, later, for Windows (domain logon). For now the login only
decides who may boot what; Windows itself still starts as the golden image's
local account. The server is not part of the domain: AD accounts cannot log
in to it, and its own accounts cannot log in to the boot menu.

Uses from `/etc/lanparty/env`:

```sh
WIN_LIVEBOOT_AD_DOMAIN=ad.lan.example.com    # the domain's DNS name, under a domain you own
WIN_LIVEBOOT_AD_ADMIN_PASSWORD=              # the domain's Administrator; Samba wants upper and
                                             # lower case, digits or symbols, 8 characters or more
```

## Layout

| | |
| --- | --- |
| realm | `WIN_LIVEBOOT_AD_DOMAIN` in capitals (`AD.LAN.EXAMPLE.COM`), NetBIOS name `LANPARTY` |
| DC | systemd-nspawn container `dc` on the party server, address `10.10.0.2`, name `dc.<WIN_LIVEBOOT_AD_DOMAIN>` |
| login names | `alice`, or `alice@<WIN_LIVEBOOT_AD_DOMAIN>` |
| host | not joined; the boot service checks logins with an LDAPS bind against the DC |
| groups | `winlive-users` (may live-boot), `winlive-admins` (may also manage the golden image) |

**A domain you own.** `lan.party` exists on the internet (`dc.ad.lan.party`
resolved to a public address on the bench), so the realm has to live under a
domain of your own, e.g. `ad.` in front of `PUBLIC_NAME` (`210-tls.md`). It needs no
DNS records on the internet: on the LAN the DC answers for it.

**Why a container.** An AD DC replaces the whole Samba configuration: one
`smb.conf`, one role, and a DC knows only domain accounts, so the `[pxe]`
share with its local `pxe` account (`startnet.php`: `net use ... /USER:pxe
pxe`), `[games]` and `[scratch]` (`300-sharing.md`) could not stay as they are.
It also runs its own DNS on port 53, where dnsmasq already is. In the
container it has its own Samba, its own port 53 and its own address, and the
host's Samba and dnsmasq stay untouched.

## Container

The container's system is Ubuntu of the host's release, with Samba (needs internet, once).
debootstrap cannot resolve virtual packages (samba's python deps), so the base system comes
first and Samba through apt inside. `samba-ad-provision` is only a "recommends" of
`samba-ad-dc`, but provision fails without it. `--settings=false`: without it `dc.nspawn`
(below) already applies and the container has no internet.

```sh run
# the container's system with Samba, once
apt install -y systemd-container debootstrap
R=/var/lib/machines/dc
if [ ! -x $R/usr/sbin/samba ]; then
	if [ ! -x $R/usr/bin/apt-get ]; then
		debootstrap --variant=minbase --components=main,universe \
			--include=systemd,systemd-sysv,dbus,iproute2 \
			"$(. /etc/os-release && echo "$VERSION_CODENAME")" $R http://archive.ubuntu.com/ubuntu
	fi
	systemd-nspawn -q --settings=false -D $R --resolv-conf=copy-host sh -c \
		'export DEBIAN_FRONTEND=noninteractive; apt-get -qq update && apt-get -qq install -y --no-install-recommends samba-ad-dc samba-ad-provision samba winbind krb5-user ldb-tools bind9-host'
fi
```

`/etc/systemd/nspawn/dc.nspawn`
```ini file=/etc/systemd/nspawn/dc.nspawn
[Exec]
Boot=yes
ResolvConf=off
Timezone=off
# Samba keeps NT ACLs in security.NTACL xattrs (sysvol): a privileged
# container (no user namespace, which systemd-nspawn@ turns on with -U)
PrivateUsers=no
Capability=CAP_SYS_ADMIN

[Network]
VirtualEthernet=yes
```

With the default `-U` of `systemd-nspawn@.service`, provisioning dies with
"Security context active token stack underflow" while setting the sysvol
ACLs: a user namespace may not write `security.*` xattrs on the host's
filesystem.

### Network: own address on the LAN segment

The container sits behind a veth pair; the host routes its /32 and answers
ARP for it on the LAN (proxy ARP), so clients reach it like any other host.
No bridge, the LAN interface stays as it is (`100-network.md`).

Inside the container (`10-` sorts before the image's own `80-container-host0.network`):

`/var/lib/machines/dc/etc/systemd/network/10-host0.network`
```ini file=/var/lib/machines/dc/etc/systemd/network/10-host0.network
[Match]
Name=host0

[Network]
Address=10.10.0.2/32
LinkLocalAddressing=no
IPv6AcceptRA=no

[Route]
Gateway=10.10.0.1
GatewayOnLink=yes
```

`/var/lib/machines/dc/etc/hostname`
```ini file=/var/lib/machines/dc/etc/hostname
dc
```

`/var/lib/machines/dc/etc/hosts`
```ini file=/var/lib/machines/dc/etc/hosts
127.0.0.1 localhost
10.10.0.2 dc.${WIN_LIVEBOOT_AD_DOMAIN} dc
```

```sh run
# networkd brings up the container's address
ln -sf /usr/lib/systemd/system/systemd-networkd.service /var/lib/machines/dc/etc/systemd/system/multi-user.target.wants/
```

On the host:

`/etc/systemd/network/20-winlive-dc.network`
```ini file=/etc/systemd/network/20-winlive-dc.network
[Match]
Name=ve-dc

[Network]
LinkLocalAddressing=no
IPv6AcceptRA=no

[Route]
Destination=10.10.0.2/32
PreferredSource=10.10.0.1
```

and proxy ARP on the LAN bridge, as a drop-in for its file from `100-network.md`:

`/etc/systemd/network/40-partylan.network.d/winlive-dc.conf`
```ini file=/etc/systemd/network/40-partylan.network.d/winlive-dc.conf
[Network]
IPv4ProxyARP=yes
```

The firewall (`120-firewall.md`) lets the LAN and the DC reach each other, and the DC ask
dnsmasq (its DNS forwarder, below):

`/etc/nftables.d/winlive-dc.nft`
```nft file=/etc/nftables.d/winlive-dc.nft
# the DC container (440-liveboot-directory.md)
table inet filter {
	chain input {
		iifname "ve-dc" meta l4proto { tcp, udp } th dport 53 accept
	}
	chain forward {
		iifname "partylan" oifname "ve-dc" accept
		iifname "ve-dc" oifname "partylan" accept
	}
}
```

```sh run
networkctl reload
nft -c -f /etc/nftables.conf
systemctl restart nftables
```

### DNS

The DC is authoritative for `WIN_LIVEBOOT_AD_DOMAIN`; dnsmasq (`140-dns-dhcp.md`) forwards
that zone to it (the more specific `server=` wins over the LAN domain's `local=`). The boot
service needs it too: it connects to `ldaps://dc.<WIN_LIVEBOOT_AD_DOMAIN>`, the name the DC's
TLS certificate is issued to. The DC forwards everything else back to dnsmasq
(`dns forwarder` below).

`/etc/dnsmasq.d/winlive-dc.conf`
```ini file=/etc/dnsmasq.d/winlive-dc.conf
server=/${WIN_LIVEBOOT_AD_DOMAIN}/10.10.0.2
```

```sh run
dnsmasq --test
systemctl restart dnsmasq
```

## Provision

The domain is created once, with the DC's address and its DNS forwarder; the container
starts with the host from then on.

```sh run
# start the DC with the host, and provision the domain once
R=/var/lib/machines/dc
machinectl enable dc
machinectl start dc 2>/dev/null || true
for _ in $(seq 60); do
	systemd-run -M dc -q -P --wait true 2>/dev/null && break
	sleep 1
done
if [ ! -e $R/var/lib/samba/private/sam.ldb ]; then
	systemd-run -M dc -q -P --wait \
		--setenv=REALM="$(echo "$WIN_LIVEBOOT_AD_DOMAIN" | tr '[:lower:]' '[:upper:]')" \
		--setenv=DOMAIN="$WIN_LIVEBOOT_AD_DOMAIN" --setenv=ADMINPASS="$WIN_LIVEBOOT_AD_ADMIN_PASSWORD" sh -ec '
		rm -f /etc/samba/smb.conf /etc/krb5.conf
		samba-tool domain provision --realm="$REALM" --domain=LANPARTY --server-role=dc \
			--dns-backend=SAMBA_INTERNAL --use-rfc2307 --host-ip=10.10.0.2 \
			--adminpass="$ADMINPASS" \
			--option="interfaces=lo host0" --option="bind interfaces only=yes" \
			--option="dns forwarder=10.10.0.1"
		cp /var/lib/samba/private/krb5.conf /etc/krb5.conf
		printf "search %s\nnameserver 127.0.0.1\n" "$DOMAIN" > /etc/resolv.conf
		# the plain file server parts, whichever of them are installed
		systemctl disable --now smbd nmbd winbind 2>/dev/null || true
		systemctl unmask samba-ad-dc
		systemctl enable --now samba-ad-dc'
fi
```

The boot service's groups:

```sh run
for group in winlive-users winlive-admins; do
	systemd-run -M dc -q -P --wait samba-tool group show "$group" >/dev/null 2>&1 ||
		systemd-run -M dc -q -P --wait samba-tool group add "$group"
done
```

Passwords need 4 characters or more and never expire: Samba's defaults (7 characters with
three kinds of characters, expiry after 42 days) are more than a party needs, and would lock
everyone out a few weeks after it.

```sh run
systemd-run -M dc -q -P --wait samba-tool domain passwordsettings set \
	--complexity=off --min-pwd-length=4 --min-pwd-age=0 --max-pwd-age=0 --history-length=0
```

## Boot service

No domain join: the boot service (`winlive-boot.py`) checks a login itself,
with one `ldapsearch` (`ldap-utils`): a simple bind as `alice@<WIN_LIVEBOOT_AD_DOMAIN>` over
LDAPS (Samba refuses simple binds without TLS) that also reads the user's
`memberOf`. The DC's TLS certificate is self-signed by Samba's own CA, which Samba creates
when it first starts; the service pins that CA.

```sh run
# the DC's CA, for the boot service
for _ in $(seq 30); do
	[ -s /var/lib/machines/dc/var/lib/samba/private/tls/ca.pem ] && break
	sleep 1
done
install -m 0644 /var/lib/machines/dc/var/lib/samba/private/tls/ca.pem /etc/lanparty/dc-ca.pem
```

`/etc/systemd/system/winlive-boot.service.d/directory.conf`
```ini file=/etc/systemd/system/winlive-boot.service.d/directory.conf
[Service]
Environment=WINLIVE_LDAP_URI=ldaps://dc.${WIN_LIVEBOOT_AD_DOMAIN}
Environment=WINLIVE_LDAP_CA=/etc/lanparty/dc-ca.pem
Environment=WINLIVE_UPN_SUFFIX=${WIN_LIVEBOOT_AD_DOMAIN}
```

The search base is the domain's own (`DC=ad,DC=lan,DC=example,DC=com`); the service derives
it from `WINLIVE_UPN_SUFFIX`. The service itself comes in `442-liveboot-menu.md`; if it is
already there, it picks the settings up now:

```sh run
systemctl daemon-reload
systemctl try-restart winlive-boot
```

```sh verify
# the DC runs, starts with the host, resolves through dnsmasq and answers LDAPS with its CA
systemctl is-enabled --quiet systemd-nspawn@dc || { echo "the DC container does not start with the host"; exit 1; }
[ "$(machinectl show dc -p State --value 2>/dev/null)" = running ] || { echo "the DC container is not running"; exit 1; }
getent hosts "dc.$WIN_LIVEBOOT_AD_DOMAIN" | grep -q '^10\.10\.0\.2 ' || { echo "dc.$WIN_LIVEBOOT_AD_DOMAIN does not resolve to 10.10.0.2"; exit 1; }
LDAPTLS_CACERT=/etc/lanparty/dc-ca.pem ldapsearch -LLL -o nettimeout=5 -H "ldaps://dc.$WIN_LIVEBOOT_AD_DOMAIN" -x -s base -b '' defaultNamingContext |
	grep -qi '^defaultNamingContext: DC=' || { echo "no LDAPS answer from dc.$WIN_LIVEBOOT_AD_DOMAIN with /etc/lanparty/dc-ca.pem"; exit 1; }
for group in winlive-users winlive-admins; do
	systemd-run -M dc -q -P --wait samba-tool group show "$group" >/dev/null 2>&1 || { echo "no group $group"; exit 1; }
done
```

## Users

The portal's admin manages the accounts in "Windows Live accounts" (`220-portal.md`): list,
add, delete, set a new password, and switch "boot" (`winlive-users`) and "admin"
(`winlive-admins`). They are not the portal's own users. The portal runs as www-data inside
Apache's sandbox (Ubuntu's unit takes away the privileges sudo would need), so it asks a
root helper over a socket that only the group www-data may connect to: systemd starts
`lanparty-aduser` (`pxe/liveboot/lanparty-aduser.py`) for each connection; it checks every
field, takes passwords from the connection only, cannot touch the built-in accounts
(Administrator, Guest, krbtgt) and only the boot service's groups. The portal shows the
section only where the socket exists.

```sh run
install -m 0755 pxe/liveboot/lanparty-aduser.py /usr/local/sbin/lanparty-aduser
```

`/etc/systemd/system/lanparty-aduser.socket`
```ini file=/etc/systemd/system/lanparty-aduser.socket
[Unit]
Description=Windows Live accounts for the portal (440-liveboot-directory.md)

[Socket]
ListenStream=/run/lanparty-aduser.sock
SocketUser=root
SocketGroup=www-data
SocketMode=0660
Accept=yes

[Install]
WantedBy=sockets.target
```

`/etc/systemd/system/lanparty-aduser@.service`
```ini file=/etc/systemd/system/lanparty-aduser@.service
[Unit]
Description=Windows Live account for the portal (440-liveboot-directory.md)

[Service]
ExecStart=/usr/local/sbin/lanparty-aduser serve
StandardInput=socket
StandardOutput=socket
StandardError=journal
```

```sh run
systemctl daemon-reload
systemctl enable --now lanparty-aduser.socket
```

```sh verify
# the portal can reach the account helper, and only the portal
systemctl is-active --quiet lanparty-aduser.socket || { echo "lanparty-aduser.socket is not listening"; exit 1; }
[ "$(stat -c '%U:%G %a' /run/lanparty-aduser.sock)" = "root:www-data 660" ] ||
	{ echo "/run/lanparty-aduser.sock is not root:www-data 660"; exit 1; }
```

Or by hand, in the container (`samba-tool` asks for the password):

```sh
machinectl shell dc /usr/bin/samba-tool user create alice
machinectl shell dc /usr/bin/samba-tool group addmembers winlive-users alice
machinectl shell dc /usr/bin/samba-tool group addmembers winlive-admins alice
```

The boot service accepts only `alice` or `alice@<WIN_LIVEBOOT_AD_DOMAIN>`: `LANPARTY\alice` and any other
suffix are refused (both would work against AD itself).

Tested on the bench (2026-10-11, with an extra UPN suffix that is gone since): a user logs
in with and without the suffix; `LANPARTY\alice`, a wrong password and an unknown user get
"Login failed", a user in no group "not in group winlive-users", the DC stopped "the
directory server does not answer"; the password is in no log.

## Later: Windows

The live copies all come from one golden image (same SID, same machine
account), so joining them to the domain needs a per-boot machine identity
(offline domain join per client, or a computer account per MAC) before a
domain logon on the live copies can work. Not done; the login only gates
the boot.
