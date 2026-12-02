<!-- requires: feature liveboot -->
# Live boot in the Windows menu

> **Tested on the test VM, not on a real server yet.** On 2026-12-01 the boot service
> (`pxe/liveboot/service/winlive-boot.py`, see its `README.md`) ran with real LVM (thin pool
> on a loop file), tgt, iPXE and WinPE: New golden image through Setup to the desktop,
> Unseal and Seal, onboarding a second NIC model with nic-onboard, live boots; the login
> against the DC of `440-liveboot-directory.md`, over HTTP and through Apache's HTTPS (with
> curl, not yet from iPXE on that VM).

How the winlive live boot (`pxe/liveboot/service/winlive-boot.py`, the "boot service") sits in
the menu chain `autoexec.ipxe` -> `win/menu.php`, behind a login. The changes
are in `autoexec.ipxe`, `win/config.php` and `win/menu.php`; this file is the
server side and the reasoning. Accounts come from the Samba AD DC
(`440-liveboot-directory.md`) and only from there: the server's own accounts play no part.

The boot service is the only place that decides: `menu.php` asks it what a
client would get (`/state`) and hands the login to it (`/login`), which
checks it against the DC.

## Flow

1. `autoexec.ipxe`, every boot: `GET /resume`. The machine an admin is
   installing or editing the golden image on gets `sanboot` of the golden
   image after a 3 second "Press any key for the menu" (a key gives the normal
   menu); every other machine gets `exit` and the normal menu.
2. Windows menu (`menu.php`): one entry **Windows Live (login)**, with a gap
   line under it when the boot service has something to say (first boot on
   this hardware, golden image being edited, no golden image yet).
3. The entry runs iPXE's `login` form, then:
   - **HTTPS first** (`config.php` `winlive.https`, Apache proxies it to the
     service). UEFI only: BIOS builds of iPXE have no HTTPS.
   - If that fails (certificate, DNS, clock, BIOS), a warning and a `y` prompt:
     **plain HTTP** to the service directly.
   - The credentials go as a **POST form** (`##params`) when the iPXE build
     has the `params` command, otherwise as an **HTTP Basic** header (iPXE
     sends the URL's `user:password@` after a 401). Neither is in a URL, so
     neither is in an access log.
4. `/login` checks the password with an LDAPS bind against the DC as the
   user's UPN (`alice@<WIN_LIVEBOOT_AD_DOMAIN>`; plain `alice` gets `@<WIN_LIVEBOOT_AD_DOMAIN>` added;
   `LANPARTY\alice` and any other suffix are refused), reading the
   user's groups in the same request: `winlive-users` may boot,
   `winlive-admins` may also manage the golden image. The answer is an iPXE menu for that user (below). Its items
   come back to `/login` the same way (same URL, same method).
5. Without a login, `/boot.ipxe` refuses (`WINLIVE_REQUIRE_LOGIN=1`), except
   for the machine in install/maintain mode.

Tested on the bench (`test/pvm.sh menu`, 2026-10-11): `params` and the POST
body on `x86_64/snponly.efi` and `x86_64-sb/snponly.efi` (iPXE 2.0.0); the
login with an AD account over the HTTP fallback (the bench's self-signed
certificate is rejected, nothing reaches the server); live boot to the
desktop; Unseal -> golden image read-write -> reboot through `/resume`
without login; curl: HTTPS through Apache with POST and Basic, wrong
password, user without group, anonymous `/boot.ipxe`; no password in any log.

## What the login gives

| | items |
| --- | --- |
| everyone in `winlive-users` | Boot (live copy, first-boot onboarding, or the golden image if this machine has it unsealed) |
| `winlive-admins`, sealed | + Unseal (golden image read-write on this machine), New golden image |
| `winlive-admins`, unsealed | + Seal, New golden image |

Admin items ask for `y` first. None of them changes a sealed image; each step is a new
revision (`441-liveboot-storage.md`):

- **New golden image** creates an empty `golden-rN` and installs Windows on it from this
  machine (below, "New golden image").
- **Unseal** creates `golden-rN` as a copy of the current revision and boots it read-write
  on this machine.
- **Seal** makes it read-only; from then on it is the current revision.

Until Seal every other machine keeps booting the previous revision, and running live
copies are left alone. After it each NIC model is onboarded again on its next boot,
because its model belongs to the old revision. Old revisions and models stay until they are
removed by hand (`441-liveboot-storage.md`, "Housekeeping").

Typical maintenance round: log in -> Unseal -> Windows boots read-write ->
update, shut down -> PXE: `/resume` boots it again until -> log in -> Seal.

**Restart once more before Seal**, until Windows comes up without an "updates" or
"undoing changes" screen. tiny11 queues a servicing transaction on its first boot that its
stripped component store cannot complete; the second boot cancels it. Sealed with it still
pending, every live copy retries it on every boot and restarts at 35% (seen on golden-r3,
2026-12-01).

**Unseal only on the golden hardware**: the golden image knows only the NIC of the machine
it was installed on (models add the others), so on any other machine it cannot reach its
disk (0x7B). Nothing checks this yet. New golden image works on any machine, which then
becomes the golden hardware.

## Server

Next to the PXE server (`400-pxe.md`, and the Windows install of `430-pxe-windows.md` and
`434-pxe-windows-11.md`, which New golden image uses) the boot service needs `tgt`,
`ldap-utils` for the login, and the thin pool of `441-liveboot-storage.md`.

Uses from `/etc/lanparty/env`: `PUBLIC_NAME` (`210-tls.md`) for the HTTPS login; without
it the login goes over plain HTTP only, after a warning. `WIN_LIVEBOOT_HTTPS_ONLY` (below)
drops the plain HTTP login altogether.

```sh run
# the boot service and its files under /srv/winlive/http
apt install -y tgt ldap-utils wimtools
install -m 0755 pxe/liveboot/service/winlive-boot.py /usr/local/sbin/winlive-boot.py
install -m 0644 pxe/liveboot/service/winlive-boot.service /etc/systemd/system/winlive-boot.service
install -d /srv/winlive/http/onboard
# the same wimboot, BCD and boot.sdi as the Windows menu (430-pxe-windows.md)
install -m 0644 /srv/pxe/win/wimboot /srv/winlive/http/wimboot
install -m 0644 /srv/pxe/win/BCD /srv/winlive/http/onboard/bcd
install -m 0644 /srv/pxe/win/boot.sdi /srv/winlive/http/onboard/boot.sdi
```

The settings, on top of the unit's own (`WINLIVE_ROOT`, `WINLIVE_IP`) and the directory's
(`440-liveboot-directory.md`): the install image of
New golden image (`434-pxe-windows-11.md`, "Liveboot golden image"; it has no default)
and windrv, which the onboarding asks for the NIC driver WinPE needs.

`/etc/systemd/system/winlive-boot.service.d/lanparty.conf`
```ini file=/etc/systemd/system/winlive-boot.service.d/lanparty.conf
[Unit]
# the pool must be there before the service looks at it (441-liveboot-storage.md)
After=winlive-disk.service

[Service]
Environment=WINLIVE_INSTALL_WIM=win11/tiny11-core.wim
Environment=WINLIVE_WINDRV_API=http://127.0.0.1/windrv/api.php
Environment=WINLIVE_WINDRV_HTTP=http://10.10.0.1/windrv
```

`/etc/systemd/system/winlive-boot.service.d/tls.conf`
```ini file=/etc/systemd/system/winlive-boot.service.d/tls.conf if=PUBLIC_NAME
[Service]
Environment=WINLIVE_HTTPS_URL=https://${PUBLIC_NAME}/winlive
```

With `WIN_LIVEBOOT_HTTPS_ONLY=yes` the password never goes over plain HTTP: the Windows menu
offers no "log in anyway" (BIOS clients, which have no HTTPS, cannot log in at all), and the
service refuses a plain HTTP login. It needs `PUBLIC_NAME` with a certificate that is still
valid on the party's day; once it has expired, nobody can log in.
`/etc/systemd/system/winlive-boot.service.d/https-only.conf`
```ini file=/etc/systemd/system/winlive-boot.service.d/https-only.conf if=WIN_LIVEBOOT_HTTPS_ONLY
[Service]
Environment=WINLIVE_HTTP_LOGIN=0
```

`/etc/apache2/conf-available/lanparty-liveboot-https-only.conf`
```apache file=/etc/apache2/conf-available/lanparty-liveboot-https-only.conf if=WIN_LIVEBOOT_HTTPS_ONLY
# the Windows menu has no plain HTTP login (pxe/win/config.php)
<Directory "/srv/pxe/win">
    SetEnv LANPARTY_WINLIVE_HTTPS_ONLY 1
</Directory>
```

```sh run if=!WIN_LIVEBOOT_HTTPS_ONLY
# switched off (again): the plain HTTP login is back
a2disconf -q lanparty-liveboot-https-only 2>/dev/null || true
rm -f /etc/systemd/system/winlive-boot.service.d/https-only.conf \
	/etc/apache2/conf-available/lanparty-liveboot-https-only.conf
```

The other settings, with their defaults, are in the service's `README.md`. Those that change
what users get:

| variable | default | |
| --- | --- | --- |
| `WINLIVE_REQUIRE_LOGIN` | `1` | `/boot.ipxe` only after a login |
| `WINLIVE_USER_GROUP` | `winlive-users` | may boot; empty = every account of the directory |
| `WINLIVE_ADMIN_GROUP` | `winlive-admins` | may also manage the golden image |
| `WINLIVE_PERSISTENT` | `0` | `1` offers persistent user branches |

The onboarding WinPE and `nic-onboard.exe` are made on Windows (below, "Onboarding WinPE"):

```sh manual
scp winpe-live.wim nic-onboard.exe 10.10.0.1:/srv/winlive/http/onboard/
```

windrv decides which NIC drivers WinPE lacks by the drivers it already has: the onboarding
WinPE is scanned once (keyed by its GUID, as `434-pxe-windows-11.md` does for its WIMs), and
the service names it by that GUID.
```sh run
# scan the onboarding WinPE into windrv and give the service its GUID
wim=/srv/winlive/http/onboard/winpe-live.wim
if [ -s "$wim" ]; then
	guid=$(wimlib-imagex info "$wim" --header | sed -n 's/^GUID *= *//p')
	known=$(python3 -c 'import sqlite3, sys; print(sqlite3.connect(sys.argv[1]).execute("SELECT count(*) FROM container WHERE guid = ?", (sys.argv[2],)).fetchone()[0])' /srv/windrv/drivers.sqlite3 "$guid")
	if [ "$known" = 0 ]; then
		/srv/windrv/windrvscan.py --database=/srv/windrv/drivers.sqlite3 --class-filter=Net "$wim"
	fi
	printf '[Service]\nEnvironment=WINLIVE_ONBOARD_GUID=%s\n' "$guid" > /etc/systemd/system/winlive-boot.service.d/onboard.conf
else
	echo "no $wim yet -- copy it over, then apply this doc again"
fi
```

```sh run
systemctl daemon-reload
systemctl enable --now tgt winlive-boot
systemctl restart winlive-boot
```

The Windows menu shows the live boot entry once the service runs: `pxe/win/config.php`
looks for `LANPARTY_WINLIVE` in Apache's environment.

`/etc/apache2/conf-available/lanparty-liveboot.conf`
```apache file=/etc/apache2/conf-available/lanparty-liveboot.conf
# the Windows menu offers the live boot (pxe/win/config.php)
<Directory "/srv/pxe/win">
    SetEnv LANPARTY_WINLIVE 1
</Directory>
```

```sh run
a2enconf lanparty-liveboot
if [ -f /etc/apache2/conf-available/lanparty-liveboot-https-only.conf ]; then
	a2enconf lanparty-liveboot-https-only
fi
apache2ctl configtest
systemctl reload apache2
```

The login is checked against the DC (`440-liveboot-directory.md`, which gives the service
`WINLIVE_LDAP_URI`, `WINLIVE_LDAP_CA` and `WINLIVE_UPN_SUFFIX`). The check runs
`ldapsearch` (`ldap-utils`) with the password on stdin, so it is not in the process list.
Groups are direct memberships (`memberOf`), compared by name. If the DC does not answer,
the client sees "the directory server does not answer" instead of "Login failed".

```sh verify
# the service runs, answers iPXE, and has what onboarding and New golden image boot
systemctl is-active --quiet tgt || { echo "tgt is not running"; exit 1; }
systemctl is-active --quiet winlive-boot || { echo "winlive-boot is not running"; exit 1; }
curl -fsS --max-time 5 'http://10.10.0.1:8080/resume?mac=00-00-00-00-00-00' | head -1 | grep -qx '#!ipxe' ||
	{ echo "the boot service does not answer /resume"; exit 1; }
for f in wimboot onboard/bcd onboard/boot.sdi onboard/winpe-live.wim onboard/nic-onboard.exe; do
	[ -s "/srv/winlive/http/$f" ] || { echo "missing /srv/winlive/http/$f"; exit 1; }
done
grep -qs '^Environment=WINLIVE_ONBOARD_GUID=.' /etc/systemd/system/winlive-boot.service.d/onboard.conf ||
	{ echo "the service does not know the onboarding WinPE's GUID"; exit 1; }
wim=$(systemctl show winlive-boot -p Environment | tr ' ' '\n' | sed -n 's/^WINLIVE_INSTALL_WIM=//p')
[ -s "/srv/pxe/win/$wim" ] || { echo "missing the install image /srv/pxe/win/$wim"; exit 1; }
# the Windows menu offers the live boot to a client that names its boot NIC
curl -gfsS --max-time 10 "http://10.10.0.1/pxe/win/menu.php?arch=x86_64&platform=efi&boot=00-11-22-33-44-55&nics[0][mac]=00-11-22-33-44-55&nics[0][ven]=8086&nics[0][dev]=100e&nics[0][busloc]=0x300" |
	grep -q '^:win_live' || { echo "the Windows menu has no live boot entry"; exit 1; }
```

### HTTPS front end

Apache terminates TLS for `PUBLIC_NAME` (`210-tls.md`). In that `*:443` vhost only, never
in the plain HTTP one:

`/etc/apache2/lanparty-ssl.d/winlive.conf`
```apache file=/etc/apache2/lanparty-ssl.d/winlive.conf if=PUBLIC_NAME
# Windows Live login (442-liveboot-menu.md)
RequestHeader set X-Forwarded-Proto https
ProxyPass /winlive/ http://127.0.0.1:8080/
```

```sh run if=PUBLIC_NAME
a2enmod proxy proxy_http headers
apache2ctl configtest
systemctl reload apache2
```

The service counts a login as HTTPS when it comes from 127.0.0.1 with
`X-Forwarded-Proto: https`; anything else is plain HTTP (a warning line in
its menu, and refused with `WIN_LIVEBOOT_HTTPS_ONLY`). Apache passes the POST
body and the `Authorization` header through and logs neither.

`PUBLIC_NAME` must resolve to the server for iPXE too (`210-tls.md`), and the client's
clock must be right: iPXE checks the certificate's validity dates against the RTC. The
Windows menu takes the name from Apache's `LANPARTY_PUBLIC_NAME` (`210-tls.md`) and sends
the login to `https://<PUBLIC_NAME>/winlive/`.

```sh verify if=PUBLIC_NAME
# the login reaches the service over HTTPS, and the menu sends it there
curl -fsS --max-time 5 "https://$PUBLIC_NAME/winlive/resume?mac=00-00-00-00-00-00" | head -1 | grep -qx '#!ipxe' ||
	{ echo "https://$PUBLIC_NAME/winlive/ does not reach the boot service"; exit 1; }
curl -gfsS --max-time 10 "http://10.10.0.1/pxe/win/menu.php?arch=x86_64&platform=efi&boot=00-11-22-33-44-55&nics[0][mac]=00-11-22-33-44-55&nics[0][ven]=8086&nics[0][dev]=100e&nics[0][busloc]=0x300" |
	grep -qF "https://$PUBLIC_NAME/winlive/" || { echo "the Windows menu does not send the login to https://$PUBLIC_NAME/winlive/"; exit 1; }
```

```sh verify if=WIN_LIVEBOOT_HTTPS_ONLY
# HTTPS only: it works for the party's days, and nothing takes a password over plain HTTP
[ -n "${PUBLIC_NAME:-}" ] || { echo "WIN_LIVEBOOT_HTTPS_ONLY needs PUBLIC_NAME (210-tls.md)"; exit 1; }
openssl x509 -checkend 604800 -noout -in "/etc/letsencrypt/live/$PUBLIC_NAME/fullchain.pem" >/dev/null ||
	{ echo "the certificate for $PUBLIC_NAME expires within 7 days: with HTTPS only, nobody could log in"; exit 1; }
curl -fsS --max-time 5 -d user=nobody -d pass=nothing "http://10.10.0.1:8080/login?mac=00-00-00-00-00-00" |
	grep -q 'Plain HTTP login disabled' || { echo "the boot service still takes logins over plain HTTP"; exit 1; }
curl -gfsS --max-time 10 "http://10.10.0.1/pxe/win/menu.php?arch=x86_64&platform=efi&boot=00-11-22-33-44-55&nics[0][mac]=00-11-22-33-44-55&nics[0][ven]=8086&nics[0][dev]=100e&nics[0][busloc]=0x300" |
	grep -q 'log in anyway' && { echo "the Windows menu still offers the plain HTTP login"; exit 1; }
exit 0
```

### Cross-signed roots (offline)

Official iPXE builds trust only the iPXE root CA. Public CAs (Let's Encrypt's
ISRG Root X1/X2, `c92eb62f.der` / `5027e795.der`) are reached through
cross-signed certificates that iPXE fetches from
`http://ca.ipxe.org/auto/<crc32 of issuer>.der` while validating.
`autoexec.ipxe` points the `crosscert` setting at a local mirror, so this
works at an offline party. The files are signed by the iPXE root CA, so plain HTTP is
fine. ca.ipxe.org re-issues them, so apply this doc again before each party while online;
offline the copy from last time stays.

```sh run if=PUBLIC_NAME
# mirror ca.ipxe.org's cross-signed certificates (needs internet; keeps the old copy without)
install -d /srv/pxe/crosscert
wget -q -r -l1 -nd -np -N -A '*.der' -P /srv/pxe/crosscert http://ca.ipxe.org/auto/ ||
	echo "ca.ipxe.org not reachable -- keeping the certificates from last time"
```

```sh verify if=PUBLIC_NAME
# the mirror has Let's Encrypt's roots
for f in c92eb62f.der 5027e795.der; do
	[ -s "/srv/pxe/crosscert/$f" ] || { echo "missing /srv/pxe/crosscert/$f"; exit 1; }
done
```

## iPXE details

- **`params` is used up by a chain.** After `chain ...##params` the default
  parameter list is gone; the next `##params` sends a GET without a body.
  `menu.php` and the service's menu therefore run
  `params --delete && params && param user ${username} && param pass ${password}`
  right before every POST. (A failed HTTPS attempt also uses it up.)
- **`login` keeps its values**: the form opens pre-filled with the last
  username and password.
- **No commands in variables**: `set x a && b` runs `b`; iPXE evaluates
  `&&`/`||` before `set` sees the line.
- **Menu text is not free text:** ` #` starts a comment anywhere in a line
  (`item --gap -- Warning #0` showed "Warning"), `${...}` is expanded, and
  leading spaces are dropped. `menu.php`'s `gap()` defuses the first two and
  wraps long lines. `##params` right after a URL is not affected.
- **BIOS**: the official `undionly.kpxe` / `ipxe.pxe` have neither `params`
  nor HTTPS (`config/general.h` turns off `PARAM_CMD` and
  `DOWNLOAD_PROTO_HTTPS` for `PLATFORM_pcbios`; the PXE ROM loads the BIOS
  iPXE into the 640 KB base memory and the TLS stack adds well over 100 KB).
  A self-built BIOS iPXE with both defined in `config/local/general.h` works.
  Until then BIOS clients log in with Basic over plain HTTP, after the
  warning.

## Notes

- **What HTTPS covers:** the password is encrypted and goes only to a server
  holding the key of `PUBLIC_NAME`'s certificate. The boot chain itself (DHCP, TFTP, menu)
  stays plain, so a rogue DHCP server could show its own login form. Closing
  that needs an iPXE with an embedded script, signed for Secure Boot.
- **Why only the login goes over HTTPS:** it is the only part with a secret. The Windows
  disk itself is iSCSI, plain TCP, and neither iPXE's nor Windows' boot initiator can
  encrypt it; DHCP and TFTP stay plain as well. Fetching wimboot and the onboarding WinPE
  over HTTPS would add little and costs: iPXE's TLS is markedly slower for a WIM of
  hundreds of MB, and every boot would depend on the certificate (and the client's clock).
- **`/resume` trusts the MAC**: whoever presents the MAC of the machine an
  admin unsealed the golden image on boots it read-write, without a login,
  until it is sealed.
- **Seal while someone edits:** sealing drops the golden image's target; a
  machine still running Windows from it loses its disk. The prompt says so;
  nothing checks.
- **No session:** every `/login` request is checked against the DC again; the
  login lives only in the client's iPXE settings until it reboots.

## Onboarding WinPE (nic-onboard)
The per-machine onboarding boot runs [`nic-onboard`](https://github.com/kr4uzi/nic-onboard)
(`vendor/nic-onboard`) in WinPE, with the new model branch attached read-write as the iSCSI disk.
It copies the driver of the NIC WinPE is using into that Windows, registers the adapter in its
offline SYSTEM hive, and offers Restart. It replaces the PowerShell
scripts (DevePXEBoot, `registrytool.exe`) used before. Tested 2026-12-01: a machine with a
Parallels e1000 NIC onboarded onto a golden image installed with its e1000e (82574L), then
live-booted to the desktop.

What it needs:
- **A stock WinPE** of the golden image's architecture: `copype amd64 C:\winpe-live`, no optional
  packages. nic-onboard needs no PowerShell, WMI or .NET; DISM is part of base WinPE. Its
  `media\sources\boot.wim` is served as `winpe-live.wim` (not recovery-compressed: wimboot cannot
  read that). Without the ADK, `pxe/win/winpe/build-winpe.ps1 -Kind Onboard` (elevated, see its
  `README.md`) downloads just the ADK's `winpe.wim` and writes it as `out\winpe-live.wim`.
- **The NIC driver loaded in WinPE** before nic-onboard starts. It comes from windrv, the way the
  Windows install menu does it (`pxe/win/menu.php`: each driver target as an `initrd`, then
  `drvload` in the generated `startnet.cmd`). So live boot also needs the `windows` feature
  (`430-pxe-windows.md`) and the NIC in windrv's library.
- **`nic-onboard.exe`**: from the GitHub Actions artifact `nic-onboard-windows-x64` of that
  repository, or built as its README says.

The boot the service sends (`<service>` is the service's own URL, port 8080):
```
sanhook <model branch, read-write>
kernel    <service>/wimboot
initrd -n ipxe-driver-target-<id>.cab <windrv>/download.php?target=<id>   # one per driver target, as in menu.php
initrd -n startnet.cmd    <service>/onboard-startnet?<nic>   # drvload the drivers, wpeinit, nic-onboard.exe
initrd -n nic-onboard.exe <service>/onboard/nic-onboard.exe
initrd -n BCD             <service>/onboard/bcd
initrd -n boot.sdi        <service>/onboard/boot.sdi
initrd -n boot.wim        <service>/onboard/winpe-live.wim
boot
```
wimboot places every `initrd -n <name>` file into `X:\Windows\System32`, so nothing has to be baked
into the image and the served `startnet.cmd` replaces WinPE's own.
The client's image must be attached (`sanhook`) before `kernel wimboot`, so WinPE sees it as the iSCSI disk.
Use `initrd -n <name> URL` throughout: wimboot goes by the image name, and with `initrd URL boot.wim` the name stays `winpe-live.wim`, so the boot manager stops with 0xc000000f.

## New golden image (Windows Setup)
New golden image installs Windows the way the Windows menu does (`pxe/win/menu.php` and
`startnet.php`: WinPE over wimboot, Setup reads the install image from the `pxe` share),
with the new golden volume attached as the iSCSI boot disk. The service sends:
```
sanhook <golden-rN, read-write>                       # disk 0 in WinPE, through iPXE's iBFT
kernel  <pxe>/wimboot
initrd -n BCD               <pxe>/BCD BCD
initrd -n boot.sdi          <pxe>/boot.sdi boot.sdi
initrd -n boot.wim          <pxe>/win11/boot.wim boot.wim
initrd -n winpeshl.ini      <pxe>/winpeshl.ini winpeshl.ini
initrd -n ipxe-startnet.cmd <pxe>/startnet.php?install-wim=<install>&unattend=<answer file>&wait-disk=1 ipxe-startnet.cmd
boot
```
- **`wait-disk=1`**: `startnet.php` waits (up to 2 minutes) until diskpart lists disk 0
  before it starts Setup. Windows connects the iSCSI disk only after `wpeinit` has
  started the network (about 2 s later, see the next section); a Setup that starts first
  finds no disk. Without the parameter `startnet.php` behaves as before.
- **The answer file** wipes disk 0 and partitions it for UEFI (`pxe/win/win11/liveboot.xml`):
  never the menu's `win11standard.xml`, which must not touch disks on its own. It installs
  as Compact OS, offline, with a local `Admin`; see the comments in the file.
- **After Setup** (`/noreboot`) `startnet.php` ends and WinPE restarts. iPXE's `/resume`
  then boots the golden volume for this MAC (install mode), where Windows finishes its
  setup.

The install image is `WINLIVE_INSTALL_WIM` ("Server" above). The other files (WinPE, answer
file, the PXE tree's URL) have defaults that match `434-pxe-windows-11.md`; the service's
`README.md` lists them.

## WinPE over iSCSI waits about 2½ minutes
Every WinPE boot with `sanhook` (golden install, maintenance, onboarding) sits on the
spinner for about 2½ minutes before WinPE starts. The live boots of installed Windows do
not (desktop after about 70 s). Measured 2026-12-01 with the ISO's `boot.wim` (build
26100) on the test VM, with a capture on the server and WinPE's logs copied to a share:

| | |
| --- | --- |
| iPXE closes its iSCSI connection, the Windows kernel starts | 0 s |
| the client sends nothing at all, not even ARP replies | 0 to 2 min 34 s |
| `winpeshl` runs, `wpeinit` starts the network (DHCP) | 2 min 34 s |
| Windows connects to the target, disk 0 appears | 1.6 s later |
| the same WinPE without `sanhook`: Enter to Setup screen, download included | 62 s |

Cause: with the iBFT that `sanhook` leaves, the kernel loads the iSCSI initiator
(`iScsiPrt`) and TCP/IP for a network boot (`BootFlags=1`) and waits for the boot disk. WinPE
has no service for the NIC yet (`e1i68x64` is missing from its SYSTEM hive); Plug and Play
only installs the NIC from user mode after the kernel has started, so the wait ends by
timeout. The installed golden image has the NIC driver registered for network boot and does
not wait.

Tried and rejected:

- `iScsiPrt\BootFlags=0` in the WinPE hive: the wait only dropped to 2 min 06 s, so the
  initiator is not the only part that waits, and the disk never appeared, because nothing
  reads the iBFT later.
- Registering the NIC in the WinPE hive in advance: needs the same per-device keys as
  `nic-onboard` writes, including an instance path that cannot be computed offline, and
  differs for every NIC.
- WinPE without an iBFT (`iscsicli` login after `wpeinit`): avoids the wait, but Windows
  Setup then most likely installs a Windows that is not set up for iSCSI boot (not tested).

So the wait stays for install and maintenance. Onboarding could avoid it, because
`nic-onboard` writes the network boot registration itself: boot WinPE without `sanhook` and
log in with `iscsicli` from `startnet.cmd` (not tried yet; `nic-onboard` then has no iBFT for
the boot MAC and needs exactly one cabled NIC).
