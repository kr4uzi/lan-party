# winlive boot service

This initial Python service serves iPXE login and boot scripts and prepares LVM thin volumes and tgt iSCSI targets for Windows live boots. It has not been tested with real LVM, tgt, Samba, iPXE, WinPE, or a Windows network boot; it is not ready for production use.

## Design map

| Document section | Where in `winlive-boot.py` |
| --- | --- |
| 440 Boot service | `Service.authenticate`, `Runner`: one LDAPS bind and direct `memberOf`, password on stdin, CA pinning |
| 441 Layout and Stage 1 | `Service.current`, `golden_fp`, `admin`: tagged, revisioned golden thin LVs |
| 441 Stages 2–3 | `Service.state`, `boot`, `snapshot`, `export`: per-NIC model and disposable live snapshots |
| 441 Stages 4–5 | `Service.boot`: optional persistent user branches; newer revisions get new model branches |
| 441 Housekeeping | `Service.reconcile`, `remove`: stale live cleanup, target recovery and busy-device retries |
| 442 Flow | `Handler.handle_request`, `login`, `static`: resume, state, login, boot, log and assets |
| 442 What the login gives | `Service.menu`, `admin`: group-specific actions and confirmation prompts |
| 442 Server and HTTPS | `main`, `Handler`: listener, settings and loopback-only forwarded HTTPS detection |
| 442 iPXE details | `Service.menu`, `safe_text`, `normalize_client`: parameter renewal, Basic fallback and escaping |
| 442 winpe-setup | `Service.winpe`, `driver`, `startnet`: wimboot, windrv CABs and nic-onboard |
| 442 New golden image | `Service.install_files`, `install_script`: the PXE tree's WinPE and `startnet.php` |

## Running

Set up by `441-liveboot-storage.md` (the LVM thin pool) and `442-liveboot-menu.md` ("Server": tgt, ldap-utils, this script as `/usr/local/sbin/winlive-boot.py`, the unit with its drop-ins, the Apache proxy), both with `apply.py`; the directory settings come from `440-liveboot-directory.md` (a drop-in made from `/etc/lanparty/env`). The service runs as root for LVM and tgt; only `127.0.0.1` with `X-Forwarded-Proto: https` is treated as HTTPS. No routing settings are changed.

Expected `/srv/winlive` layout:

```text
http/wimboot
http/onboard/{bcd,boot.sdi,winpe-live.wim,nic-onboard.exe}
logs/                       # created on first POST /log
state.json                  # edit/onboarding ownership; back up with LVM
```

New golden image boots the PXE tree's Windows install (`pxe/win`: wimboot, `startnet.php`, the `pxe` share) with the golden disk hooked; `WINLIVE_INSTALL_WIM` names the install image (442, "New golden image"). Command failures go to stderr for journald; HTTP request bodies, authorization headers and passwords are not logged. `/log` accepts 64 KiB per request and 1 MiB per MAC file.

| Variable | Default / meaning |
| --- | --- |
| `WINLIVE_ROOT` | `/srv/winlive` |
| `WINLIVE_LISTEN` | `0.0.0.0:8080` |
| `WINLIVE_IP` | `10.10.0.1`, iSCSI address |
| `WINLIVE_HTTP_URL` | `http://<WINLIVE_IP>:8080`, client-visible service URL |
| `WINLIVE_HTTPS_URL` | empty; HTTPS proxy URL used in login menus |
| `WINLIVE_REQUIRE_LOGIN`, `WINLIVE_HTTP_LOGIN` | `1`; require login for direct boot and permit HTTP login |
| `WINLIVE_USER_GROUP`, `WINLIVE_ADMIN_GROUP` | `winlive-users`, `winlive-admins`; empty user group permits all authenticated users |
| `WINLIVE_LDAP_URI`, `WINLIVE_LDAP_CA`, `WINLIVE_LDAP_BASE`, `WINLIVE_UPN_SUFFIX` | LDAPS directory settings from 440; `WINLIVE_LDAP_BASE` defaults to the suffix as `DC=` parts |
| `WINLIVE_GOLDEN_SIZE` | `64G` |
| `WINLIVE_RESUME_PAUSE` | `3` seconds of "Press any key for the menu" before `/resume` boots the edited golden image; `0` = none |
| `WINLIVE_PXE_HTTP` | `http://<WINLIVE_IP>/pxe/win`, the PXE tree as iPXE reaches it |
| `WINLIVE_BOOT_WIM`, `WINLIVE_INSTALL_WIM`, `WINLIVE_UNATTEND` | `win11/boot.wim`, none (required for New golden image), `win11/liveboot.xml`; relative to `pxe/win` |
| `WINLIVE_ONBOARD_TIMEOUT` | `1800` seconds; after this another MAC can take over and replace the unfinished model |
| `WINLIVE_PERSISTENT` | `0`; set `1` to offer persistent user branches |
| `WINLIVE_WINDRV_API`, `WINLIVE_WINDRV_HTTP`, `WINLIVE_ONBOARD_GUID` | server-side windrv API URL, client-side download base, scanned onboarding WIM GUID |

The initiating MAC's next boot finalizes its model even after the timeout, provided no other MAC has taken over. Another MAC with the same fingerprint waits until the timeout; a takeover deletes the old target and model and starts again, even if the first machine is still running. If nic-onboard fails, do not boot the incomplete model: stop the service, back up metadata, then remove that model and its onboarding entry before retrying. Orphaned writable models are rejected for manual repair.

## Tests

Run `python3 -m unittest -v` and `python3 -m py_compile winlive-boot.py test_*.py` in this directory. Tests use a fake command runner and in-memory HTTP requests. A separate real HTTP server test skips if the sandbox forbids loopback binding.

## Not done yet

- Verified on the test VM (2026-12-01, real LVM, tgt, iPXE, WinPE): New golden image, Unseal/Seal, onboarding, live boot, login against the Samba DC. Not verified: a real server, failure recovery, load. Setup NIC driver injection is not implemented. Unseal does not check that it runs on the golden hardware.
- Old revision pruning is manual. Inspect LVM origins and active users before deleting any branch. Persistent branches stay on their original revision and simultaneous use is not fenced.
- LVM and JSON changes are not transactional. Reconciliation does not reconstruct lost ownership, repair incomplete targets or verify existing target backing stores. A sealed golden LV without its fingerprint tag requires manual inspection.
- nic-onboard produces no log and generated startnet does not POST one. iSCSI targets bind to ALL as specified; restrict access to the trusted LAN.

## Doc issues and contradictions

- 441 Stage 5 proposes applying a stored NIC profile, but provides no tool for it; nic-onboard requires the actual hardware.
- nic-onboard has no success callback. The next boot from the initiating MAC is taken as success; an interrupted or failed preparation cannot be distinguished automatically.
