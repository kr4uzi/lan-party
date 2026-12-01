<!-- requires: feature liveboot -->
# Storage strategy: LVM thin branches

> **Tested on the test VM, not on a real server yet.** On 2026-12-01 the boot service
> (`pxe/liveboot/service/winlive-boot.py`, see its `README.md`) ran this layout with real LVM
> and tgt, the pool on a loop file.

How the disks behind the iSCSI targets are organised: the LVM thin layout for
golden -> model -> user branches, which `pxe/liveboot/service/winlive-boot.py` implements.
The previous service used plain files and device-mapper snapshots (see the end).

Profile capture and application (the NIC onboarding) are not
part of this file; where a stage needs them it says **MANUAL STEP**.

## Layout

```
VG winlive
└── thin pool winlive/pool
    ├── golden-r1                 read-only after seal
    │   ├── model-<fp>-r1         read-only after onboarding
    │   │   ├── live-<mac>        throwaway, recreated every boot
    │   │   └── user-<name>-<fp>  persistent, one per user and model
    │   └── model-<fp2>-r1
    └── golden-r2                 next revision (maintain -> seal)
```

- One **thin pool** holds everything. Every image is a thin volume; every
  branch is a thin snapshot of its parent. Unchanged blocks are shared, so a
  new branch costs nothing until it is written to.
- **Revisions are names**, not in-place edits: `golden-r1`, `golden-r2`, ...
  A sealed revision is never written again; maintenance always works on a
  new snapshot. Everything branched from an old revision keeps working.
- **Read-only** (`lvchange -p r`) for golden and model branches once they are
  final; only `live-*` and `user-*` are writable.
- `<fp>` = the hardware fingerprint (NIC hardware ID + PCI path), shortened
  to a hash for the LV name (LV names allow `[a-zA-Z0-9+_.-]`).
- `<mac>` in `00-1c-42-20-01-01` form, as `winlive-boot.py` already uses.

## Setup: the pool

Uses from `/etc/lanparty/env`:

```sh
WIN_LIVEBOOT_DISK=/dev/sdb             # a whole disk or partition for the images (it is wiped)
# or, without a spare disk (a VM, the test bench): a sparse file as the disk
WIN_LIVEBOOT_DISK=/var/lib/winlive/pv.img
WIN_LIVEBOOT_DISK_SIZE=200G            # only with a file: its size
```

The pool takes 80% of the volume group; the rest is room for it to grow (below).

```sh run
# the volume group winlive with the thin pool winlive/pool, once
apt install -y lvm2 thin-provisioning-tools
if [ -n "${WIN_LIVEBOOT_DISK_SIZE:-}" ]; then
	install -d "$(dirname "$WIN_LIVEBOOT_DISK")"
	[ -e "$WIN_LIVEBOOT_DISK" ] || truncate -s "$WIN_LIVEBOOT_DISK_SIZE" "$WIN_LIVEBOOT_DISK"
	losetup -j "$WIN_LIVEBOOT_DISK" | grep -q . || losetup -f "$WIN_LIVEBOOT_DISK"
	disk=$(losetup -j "$WIN_LIVEBOOT_DISK" | cut -d: -f1 | head -1)
else
	disk=$WIN_LIVEBOOT_DISK
fi
if ! vgs winlive >/dev/null 2>&1; then
	# no -y: pvcreate refuses a disk that still has a partition table or filesystem
	pvcreate "$disk"
	vgcreate winlive "$disk"
fi
if ! lvs winlive/pool >/dev/null 2>&1; then
	lvcreate --type thin-pool -l 80%VG --poolmetadatasize 1G -n pool winlive
fi
```

If `pvcreate` refuses the disk because of an old partition table or filesystem, and it
really is the right disk: `wipefs -a /dev/sdb`, then apply this doc again.

A file is attached as a loop device only until the next reboot; this unit attaches it again
before the boot service starts (`442-liveboot-menu.md`):

`/etc/systemd/system/winlive-disk.service`
```ini file=/etc/systemd/system/winlive-disk.service if=WIN_LIVEBOOT_DISK_SIZE
[Unit]
Description=Loop device for the winlive volume group (441-liveboot-storage.md)
DefaultDependencies=no
After=local-fs.target
Before=winlive-boot.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'losetup -j ${WIN_LIVEBOOT_DISK} | grep -q . || losetup -f ${WIN_LIVEBOOT_DISK}'
ExecStart=/usr/sbin/vgchange -ay winlive

[Install]
WantedBy=multi-user.target
```

```sh run if=WIN_LIVEBOOT_DISK_SIZE
systemctl daemon-reload
systemctl enable winlive-disk
```

Never let the pool fill up: when it is full, **every** volume in it fails writes at once.
LVM grows the pool by 20% whenever it is 80% full, as long as the volume group has room.
The settings are a profile attached to the pool, not a change to `lvm.conf`:

`/etc/lvm/profile/winlive-pool.profile`
```ini file=/etc/lvm/profile/winlive-pool.profile
activation {
	thin_pool_autoextend_threshold = 80
	thin_pool_autoextend_percent = 20
}
```

```sh run
lvchange --metadataprofile winlive-pool winlive/pool
```

The growing is done by `dmeventd`, which watches the pool (on by default with `lvm2`).

```sh verify
# the pool exists, is watched, grows on its own, and is not close to full
lvs winlive/pool >/dev/null 2>&1 || { echo "no thin pool winlive/pool"; exit 1; }
[ "$(lvs --noheadings -o seg_monitor winlive/pool | tr -d ' ')" = monitored ] ||
	{ echo "winlive/pool is not monitored by dmeventd: it cannot grow"; exit 1; }
[ "$(lvs --noheadings -o lv_profile winlive/pool | tr -d ' ')" = winlive-pool ] ||
	{ echo "winlive/pool has no autoextend profile"; exit 1; }
used=$(lvs --noheadings -o data_percent winlive/pool | tr -d ' ' | cut -d. -f1)
[ "$used" -lt 90 ] || { echo "winlive/pool is ${used}% full"; exit 1; }
```

```sh verify if=WIN_LIVEBOOT_DISK_SIZE
# the file is attached again after a reboot
systemctl is-enabled --quiet winlive-disk || { echo "winlive-disk.service is not enabled"; exit 1; }
losetup -j "$WIN_LIVEBOOT_DISK" | grep -q . || { echo "$WIN_LIVEBOOT_DISK is not attached"; exit 1; }
```

Watch usage:

```sh
lvs -o lv_name,lv_size,data_percent,metadata_percent winlive
```

## What the boot service does

The rest of this doc is what `winlive-boot.py` does with the pool, by hand: for
understanding it, and for repairs. Nothing here is part of the setup.

### Stage 1: golden image

New, empty golden volume (thin: allocates nothing yet):

```sh
lvcreate -V 64G --thinpool winlive/pool -n golden-r1
```

Or import the existing `golden.img` (sparse-aware, keeps holes as holes):

```sh
lvcreate -V 64G --thinpool winlive/pool -n golden-r1
dd if=/srv/winlive/golden.img of=/dev/winlive/golden-r1 bs=4M conv=sparse status=progress
```

Export it read-write for the install / maintain boot (same tgt pattern as
`winlive-boot.py`; LUN 1, direct I/O):

```sh
tgtadm --lld iscsi --op new  --mode target --tid 2 -T iqn.2026-10.party.lan:winlive:golden
tgtadm --lld iscsi --op new  --mode logicalunit --tid 2 --lun 1 \
       -b /dev/winlive/golden-r1 --bsoflags direct
tgtadm --lld iscsi --op bind --mode target --tid 2 -I ALL
tgtadm --lld iscsi --op update --mode target --tid 2 -n nop_interval -v 5
tgtadm --lld iscsi --op update --mode target --tid 2 -n nop_count -v 4
```

The NOP probes are for clients that go away. Windows never logs out of the disk it booted
from, so even after a clean shutdown its connection stays open on the server until TCP
gives up (about 15 minutes with data in flight, never when idle), and until then tgt refuses
to delete the target (`this target is still active`). With the probes tgt sends a NOP-In
every 5 s and drops the connection after 4 unanswered ones, so a client that was switched
off is gone after about 20 s. iPXE does not answer NOP-In: tgt drops its connection too, and
iPXE reconnects on its next read. A boot with probes every 2 s (3 allowed) still went
through to the login screen, and a client switched off hard lost its session after 6 s
(tested 2026-12-01).

No `thin_provisioning=1`: tgt turns Windows' TRIM (UNMAP) into a hole punch on the
volume, and LVM thin volumes have no write-zeroes, so every TRIM came back as an I/O error
(tested 2026-11-30). Without it Windows sends no TRIM; space deleted inside an image stays
allocated in the pool until the volume goes (live copies go on every boot).

Seal (after Windows shut down cleanly):

```sh
tgtadm --lld iscsi --op delete --force --mode target --tid 2
lvchange -p r winlive/golden-r1
```

Right after the shutdown the delete can still fail with `this target is still active`:
repeat it until the probes have dropped the session (at most about 20 s). The service waits
the same way in `delete_target`.

#### Next revision (maintain)

```sh
lvcreate -s -n golden-r2 winlive/golden-r1      # thin snapshot
lvchange -ay -K -p rw winlive/golden-r2         # snapshots skip activation by default (-K)
# export golden-r2 read-write as above, maintain, shut down, then:
lvchange -p r winlive/golden-r2
```

`golden-r1` stays as it was; delete it once nothing branches from it any
more (`lvs -o lv_name,origin winlive` shows the tree).

### Stage 2: model branch (one per fingerprint)

```sh
lvcreate -s -n model-<fp>-r1 winlive/golden-r1
lvchange -ay -K -p rw winlive/model-<fp>-r1
```

Export `model-<fp>-r1` read-write to the onboarding boot of a machine with
that fingerprint (tgt as above, its own tid).

**MANUAL STEP:** onboarding writes the model's NIC driver and adapter registration into
this branch (`nic-onboard.exe` in the onboarding WinPE, see `442-liveboot-menu.md`).

Then freeze it:

```sh
tgtadm --lld iscsi --op delete --force --mode target --tid <tid>
lvchange -p r winlive/model-<fp>-r1
```

### Stage 3: live boot (throwaway, every boot)

On every boot request of a client whose fingerprint has a model branch:

```sh
# drop the previous boot's copy, if any
tgtadm --lld iscsi --op delete --force --mode target --tid <tid>
lvremove -f winlive/live-<mac>

# fresh copy of the model branch
lvcreate -s -n live-<mac> winlive/model-<fp>-r1
lvchange -ay -K winlive/live-<mac>

tgtadm --lld iscsi --op new  --mode target --tid <tid> -T iqn.2026-10.party.lan:winlive:live-<mac>
tgtadm --lld iscsi --op new  --mode logicalunit --tid <tid> --lun 1 \
       -b /dev/winlive/live-<mac> --bsoflags direct
tgtadm --lld iscsi --op bind --mode target --tid <tid> -I ALL
tgtadm --lld iscsi --op update --mode target --tid <tid> -n nop_interval -v 5
tgtadm --lld iscsi --op update --mode target --tid <tid> -n nop_count -v 4
```

then answer iPXE with `sanboot iscsi:<server>:::1:iqn...:live-<mac>`.

`lvremove` of an inactive target can briefly report the LV as in use right
after the target is deleted (the same race `winlive-boot.py` handles with
`dmsetup remove --retry`); retry for a few seconds.

### Stage 4: persistent user branch

Created once per user and model, kept across boots:

```sh
lvcreate -s -n user-<name>-<fp> winlive/model-<fp>-r1
lvchange -ay -K winlive/user-<name>-<fp>
```

Exported like a live copy, but never removed on reboot. Bound to its model:
the same user on a machine with a different fingerprint gets a different
branch (`user-<name>-<fp2>`), because the NIC profile lives in the model
layer underneath.

Remove when no longer wanted:

```sh
lvremove -f winlive/user-<name>-<fp>
```

### Stage 5: golden update -> rebuild model branches

A new golden revision (`golden-r2`) does not change existing model branches;
they still sit on `golden-r1`. For each model:

```sh
lvcreate -s -n model-<fp>-r2 winlive/golden-r2
lvchange -ay -K -p rw winlive/model-<fp>-r2
```

**MANUAL STEP:** apply the model's stored NIC profile to `model-<fp>-r2`
(the same step as Stage 2; it needs the captured profile, not the hardware).

What such a profile has to contain, from tests on golden-r1 with its Intel 82574L
(2026-12-01): deleting the NIC's keys from a copy of the image and booting it over iSCSI
gave these results.

| Kept in the SYSTEM hive | Boots |
| --- | --- |
| everything except the device's `Enum\PCI\...\<instance>` entry | yes |
| only the driver service (`Services\e1i68x64`, `BootFlags=1`) | no, 0x7B |
| the service and the `Control\DeviceLocations\PCIROOT(0)#PCI(0500)\...` record | no, 0x7B |
| the service and the class instance `Control\Class\{4d36e972-...}\0000` | no, 0x7B |

- The `Enum` entry does not belong in the profile. Its instance path
  (`3&11583659&0&28`) contains a hash Windows derives from the parent device, which cannot be
  computed offline. Windows creates the entry itself during boot, under the same path, and
  takes over the old `NetCfgInstanceId`.
- The service entry alone, or with only one of the other keys, is not enough. The other
  keys are the class instance, the network identity (`Control\Network`, `NetworkSetup2`,
  the Tcpip, Tcpip6 and NetBT interfaces), the `DeviceLocations` record and the
  `DeviceClasses` entries. Which of them are strictly required was not narrowed down
  further, so the profile keeps all of them.

```sh
lvchange -p r winlive/model-<fp>-r2
```

Switch new live boots to `-r2`. Existing **user** branches stay on `-r1`:
block-level snapshots cannot be rebased onto a new parent. Either keep `-r1`
alive until those users are done, or recreate their branches from `-r2`
(their changes are lost unless user data lives elsewhere, e.g. a network
share or a separate per-user data volume).

### Housekeeping

```sh
lvs -o lv_name,origin,lv_size,data_percent,lv_attr winlive   # tree + usage
lvremove -f winlive/live-<mac>                               # stale live copies
lvremove -f winlive/golden-r1                                # only when no child left
```

On server start, remove the `live-*` volumes that no target serves and recreate the
targets. After a reboot tgt has none, so all of them go; a restart of the service alone
keeps the copies of machines that are still running.

## Compared with the previous implementation

The previous `test/winlive-boot.py` (lost):

- golden: sparse file `/srv/winlive/golden.img`
- live copy: `dmsetup create winlive-<mac> --table "0 <sectors> snapshot <golden loop> <cow loop> N 16"`,
  COW in a sparse file `/srv/winlive/cow/<mac>`, dropped on the next boot
- no model or user layer

| | dm-snapshot (before) | LVM thin |
| --- | --- | --- |
| throwaway live copy | yes | yes |
| snapshot of a snapshot | clumsy, each level slower | native, any depth |
| persistent copies | possible, fragile | normal volumes |
| space | sparse COW file per copy | one shared pool (no TRIM, see Stage 1) |
| needs | files only | a disk or partition (or loop file) as PV |
| failure mode | a COW file fills its filesystem | a full pool fails all volumes: monitor + autoextend |
