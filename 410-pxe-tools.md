<!-- feature memtest86plus: MemTest86+ in the PXE menu -->
<!-- feature clonezilla: Clonezilla in the PXE menu -->
# PXE: Linux and tools

Uses from `/etc/lanparty/env`: `FEATURES` (`memtest86plus`, `clonezilla`). TinyCore and
the tools are fetched by this doc, once (applying it again works offline).

## Ubuntu
Where the hell did I get the netboot vmlinuz + initrd from?

## TinyCore
This linux is < 100MB and therefore loads super fast. By injecting a GUI, filemanager, webbrowser and NTFS support this can be used to do rescue missions.

Run the builder with no arguments. Release, per-arch kernel versions and the package
list are constants at the top of the script, and everything it produces is written
beside it:

```sh
cd pxe/tinycorelinux && ./fetch_tcz.py
```

Copy everything except `cache/` and the script itself to `/srv/pxe/tinycore/`.

```sh run
cd pxe/tinycorelinux
if [ ! -s vmlinuz64 ]; then
	./fetch_tcz.py
fi
install -d /srv/pxe/tinycore
find . -maxdepth 1 -type f ! -name fetch_tcz.py ! -name .gitignore -exec cp {} /srv/pxe/tinycore/ \;
```

```sh verify
# everything the TinyCore menu entry loads is in place (autoexec.ipxe, :tinycore)
cd /srv/pxe/tinycore
for f in vmlinuz64 corepure64.gz extensions64.gz vmlinuz core.gz extensions.gz bootsync.sh; do
	[ -s "$f" ] || { echo "missing /srv/pxe/tinycore/$f"; exit 1; }
done
# the lst= lists the menu names are inside the extensions archives
for x in extensions64.gz extensions.gz; do
	zcat "$x" | cpio -t 2>/dev/null | grep -q 'onboot_efi\.lst$' || { echo "$x has no onboot lists"; exit 1; }
done
```

## MemTest86
Note: UEFI only, but Secure Boot enabled!

```sh run
mkdir -p /srv/pxe/tools
if [ ! -s /srv/pxe/tools/memtest86-usb.img ]; then
	cd /tmp
	wget https://www.memtest86.com/downloads/memtest86-usb.zip
	unzip -j memtest86-usb.zip memtest86-usb.img -d /srv/pxe/tools
	rm memtest86-usb.zip
fi
```

```sh verify
# MemTest86's image is in place
[ -s /srv/pxe/tools/memtest86-usb.img ]
```

## MemTest86+
memtest.org's "Binary Files" (for PXE and chainloading): one file per architecture,
`mt86p_900_x86_64` and so on, which the menu chains directly. The version is the one
`pxe/autoexec.ipxe` names (`set mt86p_ver 900` is 9.00): to update, change it there and
apply this doc again.

```sh run if=feature:memtest86plus
ver=$(sed -n 's/^set mt86p_ver //p' pxe/autoexec.ipxe)
v="${ver%??}.${ver#"${ver%??}"}"   # 900 -> 9.00, as memtest.org writes it
if [ ! -s "/srv/pxe/tools/mt86p_${ver}_x86_64" ]; then
	mkdir -p /srv/pxe/tools
	cd /tmp
	wget -nv "https://memtest.org/download/v$v/mt86plus_$v.binaries.zip"
	unzip -o "mt86plus_$v.binaries.zip" -d /srv/pxe/tools
	rm "mt86plus_$v.binaries.zip"
fi
```

```sh verify if=feature:memtest86plus
# the MemTest86+ binary the menu chains (autoexec.ipxe: mt86p_ver, x86_64) is there
ver=$(sed -n 's/^set mt86p_ver //p' pxe/autoexec.ipxe)
[ -s "/srv/pxe/tools/mt86p_${ver}_x86_64" ] || { echo "missing /srv/pxe/tools/mt86p_${ver}_x86_64"; exit 1; }
```

## Clonezilla
Clonezilla helps with creating backups and also reapplying those. Helpful in case a quick backup is required and needs to be restored later.

The AMD64 zip (Debian-based) boots with Secure Boot on: its `EFI/boot/bootx64.efi` is
Debian's shim (signed by Microsoft) and its kernel is signed by Debian, so the menu loads
that shim first, as it does for the thin client (`420-pxe-thinclient.md`).

The version is pinned: SourceForge keeps every release (the NCHC mirror only the newest),
and the checksum is the one NCHC publishes beside it
(https://free.nchc.org.tw/clonezilla-live/stable/SHA256SUMS). To update, change both
and apply this doc again.
```sh run if=feature:clonezilla
ver=3.3.5-3
sum=6383d08d78a903b45573a31f53c95c2ab928ab69f39a5fe18f83d46209a029b5
dir=/srv/pxe/tools/clonezilla
if ! grep -qsx "clonezilla-live-$ver-amd64" "$dir/Clonezilla-Live-Version"; then
	work=$(mktemp -d /var/tmp/clonezilla.XXXXXX)
	cd "$work"
	wget -nv -O clonezilla.zip \
		"https://downloads.sourceforge.net/project/clonezilla/clonezilla_live_stable/$ver/clonezilla-live-$ver-amd64.zip"
	echo "$sum  clonezilla.zip" | sha256sum -c --quiet
	unzip -q clonezilla.zip live/vmlinuz live/initrd.img live/filesystem.squashfs \
		live/Clonezilla-Live-Version EFI/boot/bootx64.efi
	mkdir -p "$dir"
	mv live/vmlinuz live/initrd.img live/filesystem.squashfs "$dir/"
	mv EFI/boot/bootx64.efi "$dir/shimx64.efi"
	mv live/Clonezilla-Live-Version "$dir/"   # last: this version is complete
	cd / && rm -rf "$work"
fi
```

```sh verify if=feature:clonezilla
# the files the CloneZilla entry loads are there (shimx64.efi: with Secure Boot on)
for f in vmlinuz initrd.img filesystem.squashfs shimx64.efi; do
	[ -s "/srv/pxe/tools/clonezilla/$f" ] || { echo "missing /srv/pxe/tools/clonezilla/$f"; exit 1; }
done
```
