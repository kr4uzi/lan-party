<!-- requires: feature liveboot -->
# PXE: Windows Embedded

> **Informational only:** nothing to set up, `apply.py` has nothing to run here.

The golden image of the live boot (`442-liveboot-menu.md`) is tiny11 (Windows 11). For
Windows 7 and 8 the Embedded editions are suited for an iSCSI live boot too:

- Windows Embedded Standard 7: https://www.microsoft.com/en-us/download/details.aspx?id=11887
- Windows Embedded 8 Standard: https://www.microsoft.com/en-us/download/details.aspx?id=37019
- Windows Embedded 8.1 Industry: https://www.microsoft.com/en-us/download/details.aspx?id=40745

The service's "New golden image" installs with `pxe/win/win11/liveboot.xml`, which is for
Windows 11 only. On Windows 7 with UEFI the disk has to be partitioned by hand in Setup
(SHIFT + F10):

```
diskpart
list disk
select disk 0
clean
convert gpt

create partition efi size=100
format quick fs=fat32 label="EFI"
assign letter=S

create partition primary
format quick fs=ntfs label="OS"
assign letter=C

exit
```
