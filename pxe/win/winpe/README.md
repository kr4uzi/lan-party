# WinPE images without the ADK

`build-winpe.ps1` builds the WinPE images of the PXE setup on a plain Windows 11
machine, without installing the Windows ADK or AIK:

| Image | Served as | Contents | Doc |
| --- | --- | --- | --- |
| `boot.wim` | `/srv/pxe/win/win11/boot.wim` | ADK `winpe.wim` + WinPE-WMI, -SecureStartup, -Setup, -Setup-Client (each with `en-us`) | `434-pxe-windows-11.md` |
| `winpe-live.wim` | `/srv/winlive/http/onboard/winpe-live.wim` | stock `winpe.wim` | `442-liveboot-menu.md` |
| `boot_x86_64.wim` (`-Kind Win7` only) | `/srv/pxe/win/win7/boot_x86_64.wim` | WinPE 3.1 `winpe.wim` + WinPE-Setup, -Setup-Client (each with `en-us`) | `432-pxe-windows-7.md` |

From an elevated PowerShell ("Run as administrator"):

```ps
powershell -ExecutionPolicy Bypass -File .\build-winpe.ps1
```

Both images end up in `out\` next to the script (`boot.wim` 350 MB, `winpe-live.wim`
324 MB). About 1 GB is downloaded from Microsoft and deleted afterwards; the build
itself takes about 5 minutes. `-Kind Win7` downloads about 145 MB and takes about a
minute (`boot_x86_64.wim` 140 MB).

| Parameter | |
| --- | --- |
| `-Kind Install\|Onboard\|All\|Win7` | which image(s); default `All` = Install and Onboard |
| `-OutDir <dir>` | default `out\` next to the script |
| `-Work <dir>` | scratch dir (downloads, mount), about 4 GB on NTFS; default `%TEMP%\winpe-build`, removed afterwards |
| `-AdkFwlink <url>` | the ADK's "Windows PE add-on" link; default ADK 10.1.26100.9457 (`fwlink 2289981`) |
| `-DownloadBase <url>` | override the download base (see below) |
| `-KeepDownloads` | keep `<Work>\download`; a later run reuses what still matches its hash |
| `-ListOnly` | show which cabinets would be fetched and stop (needs no elevation) |

Requirements: Windows PowerShell 5.1, an elevated prompt (DISM mounts the image) and a
host DISM at least as new as the WinPE: Windows 11 24H2 (build 26100) or later for
ADK 10.1.26100. The script checks the build before it downloads the cabinets.
ADK 10.1.28000.1 had driver-loading issues (`434-pxe-windows-11.md`), so the default
link stays on 10.1.26100.

## How it works

The "Windows PE add-on" installer (`adkwinpesetup.exe`) is a WiX Burn bootstrapper
(`430-pxe-windows.md`, "The ADK's bare WinPE, downloaded on Linux"):

1. Its PE section `.wixburn` gives the offset and size of the attached UX cabinet;
   `expand.exe` unpacks it, file `0` is the Burn manifest: every MSI and cabinet with
   its size and SHA1, but no URL. The bootstrapper itself is checked by its Microsoft
   Authenticode signature.
2. The download base is the fwlink in the UX files that redirects to `.../adkwinpeaddons/`
   (`fwlink 2290318` for 10.1.26100.9457); the manifest's `Installers\...` paths are
   relative to it.
3. All the bundle's MSIs (about 4 MB; the cabinets are external) are downloaded and their
   `File`, `Component`, `Directory` and `Media` tables exported through the
   `WindowsInstaller.Installer` COM object. A file's install path (`Directory`) tells
   amd64 from arm64; its `Sequence` gives the cabinet (`Media`); inside the cabinet the
   file is named by its key (`fil...`).
4. Only the cabinets holding the wanted files are downloaded, checked against the
   manifest's SHA1, and the files taken out with `expand.exe -F:<key>`.
5. The host's `dism.exe` mounts `winpe.wim`, adds the packages in the doc's order (WMI
   is a dependency of SecureStartup), `/Gen-LangINI`, `/Cleanup-Image
   /StartComponentCleanup /ResetBase`, commits, and `/Export-Image /Compress:max`. The
   result's WIM header is checked: not LZMS (recovery compression), which wimboot
   cannot read.

For 10.1.26100.9457 that is three cabinets, 947 MB:

| File (amd64) | MSI | Cabinet |
| --- | --- | --- |
| `en-us\winpe.wim` | Windows PE wims (DesktopEditions) | `a6296c5a6eec9ca02b431ed0461b952d.cab` (322 MB) |
| `WinPE_OCs\WinPE-*.cab` | Windows PE Optional Packages (DesktopEditions) | `9722214af0ab8aa9dffb6cfdafd937b7.cab` (319 MB) |
| `WinPE_OCs\en-us\WinPE-*_en-us.cab` | Windows PE Optional Packages (DesktopEditions) | `3ffff92a2c7e8b2f1a6e85afeaa027ca.cab` (305 MB) |

## Windows 7 (WinPE 3.1)

The Windows AIK for Windows 7 is no longer needed as a whole: the "Windows AIK for
Windows 7 SP1 Supplement" (download id 5188, `waik_supplement_en-us.iso`, 1.3 GB) holds
the complete WinPE 3.1 `PETools` (meant to be copied over the AIK's) as plain files.
WinPE 3.1 has the SP1 kernel (build 7601), WinPE 3.0 from `KB3AIK_EN.iso` (1.7 GB,
cabinets inside MSIs) the RTM one (7600), so only the supplement is used.

The script reads the ISO 9660 directory over HTTP ranges and fetches just these, about
145 MB:

| File | SHA1 |
| --- | --- |
| `AMD64\WINPE.WIM` | `C4198AB18DA5BE0B5274976E9F93D46A0842BE01` |
| `AMD64\WINPE_FPS\WINPE-SETUP.CAB` | `763096FFE9B73CE17FB4553758D9A5B1AB8004C6` |
| `AMD64\WINPE_FPS\EN-US\WINPE-SETUP_EN-US.CAB` | `855FEE82D9BD83E8D94526909D66DA7C418E3172` |
| `AMD64\WINPE_FPS\WINPE-SETUP-CLIENT.CAB` | `E3DE751308010763287DA4CD6BB2608EFED36EB5` |
| `AMD64\WINPE_FPS\EN-US\WINPE-SETUP-CLIENT_EN-US.CAB` | `727E3B79D25300B12E96E7B4AF1A3304D8B9CA65` |

Microsoft publishes no hash for the ISO and these files carry no Authenticode
signature, so the SHA1s are pinned: taken from a full download (2026-12-01) whose SHA1,
`3B0627003AC43B93199F521A1472C8747CDAFE41`, matches the one archived for that download
(legacyupdate.net's Download Center archive, from Wayback Machine indexes). The ISO's
size is checked before anything is read. Then the same DISM steps as for Windows 11,
without `/Cleanup-Image` (Windows 8 and later only); the host DISM services the 6.1
image.

## Failure

On failure the mount is discarded (`/Unmount-Image /Discard`, `/Cleanup-Wim`) and the
scratch dir removed; a mount left over from an aborted run is discarded at the next start.
