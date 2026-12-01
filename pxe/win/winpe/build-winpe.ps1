<#
.SYNOPSIS
Builds the PXE setup's WinPE images without installing the Windows ADK.

.DESCRIPTION
Downloads the ADK "Windows PE add-on" bootstrapper, reads its Burn manifest, downloads
only the cabinets that hold the amd64 winpe.wim (and, for -Kind Install, the optional
components), checks each against the manifest's SHA1 and builds with the host's DISM:

  Install  boot.wim        winpe.wim + WinPE-WMI, -SecureStartup, -Setup, -Setup-Client
                           (each with en-us), served as /srv/pxe/win/win11/boot.wim
  Onboard  winpe-live.wim  stock winpe.wim, served as /srv/winlive/http/onboard/winpe-live.wim
  Win7     boot_x86_64.wim WinPE 3.1 (Windows AIK SP1 supplement) + WinPE-Setup, -Setup-Client
                           (each with en-us), served as /srv/pxe/win/win7/boot_x86_64.wim

All are exported with /Compress:max (LZX): neither wimboot nor WinPE 3.1 reads recovery (LZMS)
compression.
Needs an elevated prompt (DISM mount) and a DISM at least as new as the WinPE build
(Windows 11 24H2 or later for ADK 10.1.26100).

.PARAMETER Kind
Install, Onboard, All (default: Install and Onboard) or Win7.

.PARAMETER OutDir
Where the WIMs go. Default: out\ next to this script.

.PARAMETER Work
Scratch directory (downloads, mount point); needs about 4 GB on an NTFS volume.
Removed afterwards, except the downloads with -KeepDownloads.

.PARAMETER AdkFwlink
The "Windows PE add-on" download link. Default: ADK 10.1.26100.9457 (fwlink 2289981).

.PARAMETER DownloadBase
The URL the manifest's Installers\ paths are relative to. Default: found from the
bootstrapper's fwlinks (the one that redirects to .../adkwinpeaddons/).

.PARAMETER KeepDownloads
Keep the downloaded files in <Work>\download; a later run reuses those that still match.

.PARAMETER ListOnly
Download the bootstrapper and the MSIs, show which cabinets would be fetched, and stop.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\build-winpe.ps1
#>
[CmdletBinding()]
param(
    [ValidateSet('Install', 'Onboard', 'All', 'Win7')]
    [string]$Kind = 'All',
    [string]$OutDir,
    [string]$Work = (Join-Path $env:TEMP 'winpe-build'),
    [string]$AdkFwlink = 'https://go.microsoft.com/fwlink/?linkid=2289981',
    [string]$DownloadBase,
    [switch]$KeepDownloads,
    [switch]$ListOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Arch = 'amd64'
# Installed as the doc lists them: WMI is a dependency of SecureStartup.
$OptionalComponents = 'WinPE-WMI', 'WinPE-SecureStartup', 'WinPE-Setup', 'WinPE-Setup-Client'

# Windows 7: WinPE 3.1 (build 7601, SP1) from the "Windows AIK for Windows 7 SP1 Supplement"
# (download id 5188). Its ISO has amd64\winpe.wim and WinPE_FPs\*.cab as plain files, so only
# those are read out of it (HTTP ranges, about 145 MB of 1.3 GB). Microsoft publishes no hash
# and the files are not Authenticode-signed: the SHA1s below were taken from a full download
# (2026-12-01) whose SHA1, 3B0627003AC43B93199F521A1472C8747CDAFE41, matches the one archived
# for this download (legacyupdate.net's Download Center archive, from the Wayback Machine).
$Win7Iso = 'https://download.microsoft.com/download/0/4/c/04c805cc-4c04-4d76-be80-7d67b951cf73/waik_supplement_en-us.iso'
$Win7IsoSize = 1353234432
$Win7Files = [ordered]@{   # in the doc's order (432-pxe-windows-7.md)
    'winpe.wim'                    = 'AMD64/WINPE.WIM', 'C4198AB18DA5BE0B5274976E9F93D46A0842BE01'
    'winpe-setup.cab'              = 'AMD64/WINPE_FPS/WINPE-SETUP.CAB', '763096FFE9B73CE17FB4553758D9A5B1AB8004C6'
    'winpe-setup_en-us.cab'        = 'AMD64/WINPE_FPS/EN-US/WINPE-SETUP_EN-US.CAB', '855FEE82D9BD83E8D94526909D66DA7C418E3172'
    'winpe-setup-client.cab'       = 'AMD64/WINPE_FPS/WINPE-SETUP-CLIENT.CAB', 'E3DE751308010763287DA4CD6BB2608EFED36EB5'
    'winpe-setup-client_en-us.cab' = 'AMD64/WINPE_FPS/EN-US/WINPE-SETUP-CLIENT_EN-US.CAB', '727E3B79D25300B12E96E7B4AF1A3304D8B9CA65'
}

function Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Info([string]$Text) { Write-Host "    $Text" }

function Invoke-Native {
    param([string]$Exe, [string[]]$Arguments, [int[]]$Ok = @(0), [switch]$Quiet)
    # Windows PowerShell turns a native program's stderr into errors; under 'Stop' they would throw
    $ErrorActionPreference = 'Continue'
    Info ("$Exe " + ($Arguments -join ' '))
    if ($Quiet) { $out = & $Exe @Arguments 2>&1 | ForEach-Object { "$_" } } else {
        # DISM's progress bar arrives as one line per step through a pipe: leave those out
        & $Exe @Arguments 2>&1 | ForEach-Object { "$_" } |
            Where-Object { $_ -notmatch '^\s*(\[[=\s.0-9%]*\])?\s*$' } | Out-Host
    }
    if ($Ok -notcontains $LASTEXITCODE) {
        if ($Quiet) { $out | Out-Host }
        throw "$Exe failed with exit code $LASTEXITCODE"
    }
    if ($Quiet) { $out }
}

function Format-Size([long]$Bytes) { '{0:N0} MB' -f ($Bytes / 1MB) }

# --- downloads -----------------------------------------------------------------------

function Get-FileSha {
    param([string]$Path, [string]$Hash)
    $alg = switch ($Hash.Length) { 40 { 'SHA1' } 64 { 'SHA256' } 128 { 'SHA512' } default { throw "unknown hash length: $Hash" } }
    (Get-FileHash -LiteralPath $Path -Algorithm $alg).Hash
}

function Save-Url {
    # Downloads $Url to $Path; with $Hash, an existing matching file is reused and a
    # mismatch is an error (a truncated or wrong download is caught here, not in expand).
    # With -Offset, only $Size bytes from there are fetched (an HTTP range: one file on an ISO).
    param([string]$Url, [string]$Path, [string]$Hash, [long]$Size = 0, [long]$Offset = -1)
    if ($Hash -and (Test-Path -LiteralPath $Path) -and (Get-FileSha $Path $Hash) -eq $Hash) {
        Info "have $(Split-Path -Leaf $Path)"
        return
    }
    $label = Split-Path -Leaf $Path
    if ($Size) { $label += " ($(Format-Size $Size))" }
    Info "get  $label"
    $request = [Net.HttpWebRequest]::Create($Url)
    $request.UserAgent = 'build-winpe.ps1'
    if ($Offset -ge 0) { $request.AddRange($Offset, $Offset + $Size - 1) }
    $response = $request.GetResponse()
    try {
        $total = $response.ContentLength
        if ($Offset -ge 0 -and ($response.StatusCode -ne 'PartialContent' -or $total -ne $Size)) {
            throw "$Url did not return the requested range"
        }
        $in = $response.GetResponseStream()
        $out = [IO.File]::Create($Path)
        try {
            $buffer = New-Object byte[] (1MB)
            $done = 0L; $next = 100MB
            while (($n = $in.Read($buffer, 0, $buffer.Length)) -gt 0) {
                $out.Write($buffer, 0, $n)
                $done += $n
                if ($done -ge $next -and $total -gt 0) {
                    Info ('     {0} of {1}' -f (Format-Size $done), (Format-Size $total))
                    $next += 100MB
                }
            }
        } finally { $out.Close(); $in.Close() }
    } finally { $response.Close() }
    if ($Hash) {
        $got = Get-FileSha $Path $Hash
        if ($got -ne $Hash) {
            Remove-Item -LiteralPath $Path -Force
            throw "$(Split-Path -Leaf $Path): hash $got, expected $Hash"
        }
    }
}

function Get-Redirect([string]$Url) {
    $request = [Net.HttpWebRequest]::Create($Url)
    $request.Method = 'HEAD'
    $request.AllowAutoRedirect = $false
    $request.UserAgent = 'build-winpe.ps1'
    try {
        $response = $request.GetResponse()
        try { $response.Headers['Location'] } finally { $response.Close() }
    } catch { $null }
}

# --- files on an ISO, read in place -------------------------------------------------------

function Read-UrlRange([string]$Url, [long]$Offset, [int]$Length) {
    $request = [Net.HttpWebRequest]::Create($Url)
    $request.UserAgent = 'build-winpe.ps1'
    $request.AddRange($Offset, $Offset + $Length - 1)
    $response = $request.GetResponse()
    try {
        if ($response.StatusCode -ne 'PartialContent') { throw "$Url does not support ranges" }
        $in = $response.GetResponseStream()
        $buffer = New-Object byte[] $Length
        $done = 0
        while ($done -lt $Length) {
            $n = $in.Read($buffer, $done, $Length - $done)
            if ($n -le 0) { throw "$Url ended early" }
            $done += $n
        }
    } finally { $response.Close() }
    , $buffer
}

function Find-IsoFile([string]$Url, [string]$Path) {
    # ISO 9660: the primary volume descriptor is sector 16 (2048-byte sectors), its root
    # directory record at offset 156. A directory record: length at +0, extent (sector) at +2,
    # size at +10, flags at +25 (2 = directory), name length at +32, name (NAME.EXT;1) at +33.
    $pvd = Read-UrlRange $Url (16 * 2048) 2048
    if ($pvd[0] -ne 1 -or [Text.Encoding]::ASCII.GetString($pvd, 1, 5) -ne 'CD001') { throw "$Url is not an ISO 9660 image" }
    $extent = [BitConverter]::ToUInt32($pvd, 158)
    $size = [BitConverter]::ToUInt32($pvd, 166)
    $isDir = $true
    foreach ($part in $Path -split '/') {
        if (-not $isDir) { throw "$Path`: $part is below a file" }
        $dir = Read-UrlRange $Url ([long]$extent * 2048) $size
        $hit = $null
        $i = 0
        while ($i -lt $dir.Length) {
            $length = $dir[$i]
            if ($length -eq 0) { $i = ([int][math]::Floor($i / 2048) + 1) * 2048; continue }   # records do not cross sectors
            $name = [Text.Encoding]::ASCII.GetString($dir, $i + 33, $dir[$i + 32]) -replace ';\d+$', ''
            if ($name -eq $part) {
                $hit = [BitConverter]::ToUInt32($dir, $i + 2), [BitConverter]::ToUInt32($dir, $i + 10), (($dir[$i + 25] -band 2) -ne 0)
                break
            }
            $i += $length
        }
        if (-not $hit) { throw "$Path is not on the ISO" }
        $extent, $size, $isDir = $hit
    }
    [pscustomobject]@{ Offset = [long]$extent * 2048; Size = [long]$size }
}

# --- the Burn bootstrapper --------------------------------------------------------------

function Expand-BurnUx {
    # A WiX Burn bundle keeps its attached containers after the engine stub; the PE section
    # ".wixburn" says where: magic 0x00F14300, stub size at +24, container count at +44,
    # container sizes from +48. Container 0 is the UX cabinet, whose file "0" is the manifest.
    param([string]$Exe, [string]$Dest)
    $bytes = [IO.File]::ReadAllBytes($Exe)
    $pe = [BitConverter]::ToInt32($bytes, 0x3C)
    if ([Text.Encoding]::ASCII.GetString($bytes, $pe, 4) -ne "PE`0`0") { throw "$Exe is not a PE file" }
    $sections = [BitConverter]::ToUInt16($bytes, $pe + 6)
    $optional = [BitConverter]::ToUInt16($bytes, $pe + 20)
    $burn = $null
    for ($i = 0; $i -lt $sections; $i++) {
        $o = $pe + 24 + $optional + 40 * $i
        if ([Text.Encoding]::ASCII.GetString($bytes, $o, 8).TrimEnd([char]0) -eq '.wixburn') {
            $burn = [BitConverter]::ToUInt32($bytes, $o + 20)
        }
    }
    if ($null -eq $burn -or [BitConverter]::ToUInt32($bytes, $burn) -ne 0x00F14300) {
        throw "$Exe has no WiX Burn section: not the ADK's WinPE add-on bootstrapper?"
    }
    $stub = [BitConverter]::ToUInt32($bytes, $burn + 24)
    $uxSize = [BitConverter]::ToUInt32($bytes, $burn + 48)
    if ([Text.Encoding]::ASCII.GetString($bytes, $stub, 4) -ne 'MSCF') { throw "no cabinet at the UX container offset $stub" }
    $cab = Join-Path $Dest 'ux.cab'
    $fs = [IO.File]::Create($cab)
    try { $fs.Write($bytes, $stub, $uxSize) } finally { $fs.Close() }
    $ux = Join-Path $Dest 'ux'
    $null = New-Item -ItemType Directory -Force $ux
    $null = Invoke-Native expand.exe @('-F:*', $cab, $ux) -Quiet
    $manifest = Join-Path $ux '0'
    if (-not (Test-Path -LiteralPath $manifest)) { throw "the UX cabinet has no manifest" }
    $manifest
}

function Find-DownloadBase {
    # The manifest's payloads have no URLs. One of the fwlinks in the UX files redirects to
    # .../adkwinpeaddons/; the payloads' FilePath (Installers\...) is relative to that.
    param([string]$UxDir)
    $links = @{}
    foreach ($file in Get-ChildItem -LiteralPath $UxDir -File) {
        $bytes = [IO.File]::ReadAllBytes($file.FullName)
        foreach ($encoding in [Text.Encoding]::ASCII, [Text.Encoding]::Unicode) {
            $text = $encoding.GetString($bytes)
            foreach ($m in [regex]::Matches($text, 'go\.microsoft\.com/fwlink/?\?[Ll]ink[Ii][Dd]=\d+')) { $links[$m.Value] = 1 }
        }
    }
    foreach ($link in $links.Keys) {
        $location = Get-Redirect "https://$link"
        if ($location -and $location -match '/adkwinpeaddons/?$') {
            Info "download base: $link -> $location"
            return $location.TrimEnd('/') + '/'
        }
    }
    throw "none of the bootstrapper's fwlinks leads to .../adkwinpeaddons/; pass -DownloadBase"
}

# --- MSI tables ---------------------------------------------------------------------------

function Read-MsiTables {
    # Exports the tables as IDT text (one COM call each; reading rows through COM is slow
    # for a File table with thousands of rows) and returns them as arrays of string arrays.
    param([string]$Msi, [string]$Dir, [string[]]$Tables)
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $db = $installer.GetType().InvokeMember('OpenDatabase', 'InvokeMethod', $null, $installer, @($Msi, 0))
    $result = @{}
    try {
        foreach ($table in $Tables) {
            $file = "$([IO.Path]::GetFileNameWithoutExtension($Msi)).$table.idt"
            [void]$db.GetType().InvokeMember('Export', 'InvokeMethod', $null, $db, @($table, $Dir, $file))
            $lines = [IO.File]::ReadAllLines((Join-Path $Dir $file))
            $result[$table] = @($lines | Select-Object -Skip 3 | ForEach-Object { , ($_ -split "`t") })
        }
    } finally {
        [void][Runtime.InteropServices.Marshal]::ReleaseComObject($db)
        [void][Runtime.InteropServices.Marshal]::ReleaseComObject($installer)
    }
    $result
}

function Get-MsiFiles {
    # Every file of an MSI with its install path (from Directory), its key (the name inside
    # the cabinet) and its cabinet (the Media row whose LastSequence covers its Sequence).
    param([string]$Msi, [string]$Dir)
    $t = Read-MsiTables $Msi $Dir @('File', 'Component', 'Directory', 'Media')
    $dirs = @{}
    foreach ($row in $t['Directory']) { $dirs[$row[0]] = $row }
    $paths = @{}
    function Resolve-Dir([string]$Id) {
        if ($paths.ContainsKey($Id)) { return $paths[$Id] }
        $row = $dirs[$Id]
        $name = ($row[2] -split ':')[0]          # target[:source]
        $name = ($name -split '\|')[-1]          # short|long
        $parent = $row[1]
        if (-not $parent -or $parent -eq $Id) { $path = '' }
        else {
            $path = Resolve-Dir $parent
            if ($name -ne '.') { $path = if ($path) { "$path\$name" } else { $name } }
        }
        $paths[$Id] = $path
        $path
    }
    $components = @{}
    foreach ($row in $t['Component']) { $components[$row[0]] = $row[2] }   # Component, ComponentId, Directory_
    $media = @($t['Media'] | Sort-Object { [int]$_[1] })                  # DiskId, LastSequence, DiskPrompt, Cabinet
    foreach ($row in $t['File']) {                                          # File, Component_, FileName, FileSize, Version, Language, Attributes, Sequence
        $sequence = [int]$row[7]
        $cab = ($media | Where-Object { [int]$_[1] -ge $sequence } | Select-Object -First 1)
        $cabinet = if ($cab) { $cab[3] } else { '' }
        [pscustomobject]@{
            Key     = $row[0]
            Path    = (Resolve-Dir $components[$row[1]]) + '\' + ($row[2] -split '\|')[-1]
            Size    = [long]$row[3]
            Cabinet = $cabinet
        }
    }
}

# --- WIM helpers ---------------------------------------------------------------------------

function Get-WimHeader([string]$Path) {
    # WIM header: flags at 0x10 (0x20000 XPRESS, 0x40000 LZX, 0x80000 LZMS), boot index at 0x78
    $fs = [IO.File]::OpenRead($Path)
    try { $h = New-Object byte[] 0xD0; [void]$fs.Read($h, 0, $h.Length) } finally { $fs.Close() }
    if ([Text.Encoding]::ASCII.GetString($h, 0, 5) -ne 'MSWIM') { throw "$Path is not a WIM" }
    $flags = [BitConverter]::ToUInt32($h, 0x10)
    [pscustomobject]@{
        Compression = if ($flags -band 0x80000) { 'LZMS' } elseif ($flags -band 0x40000) { 'LZX' } elseif ($flags -band 0x20000) { 'XPRESS' } else { 'none' }
        BootIndex   = [BitConverter]::ToUInt32($h, 0x78)
        Images      = [BitConverter]::ToUInt32($h, 0x2C)
    }
}

function Get-WimBuild([string]$Path) {
    $info = Invoke-Native dism.exe @('/English', '/Get-WimInfo', "/WimFile:$Path", '/Index:1') -Quiet
    foreach ($line in $info) {
        # "Version : 6.1.7601" is the image's; DISM's own banner line is "Version: 10.0..."
        if ($line -match '^Version\s+:\s*\d+\.\d+\.(\d+)') { return [int]$Matches[1] }
    }
    throw "no version in dism /Get-WimInfo of $Path"
}

function Assert-Dism([int]$ImageBuild) {
    $dismBuild = (Get-Item (Join-Path $env:SystemRoot 'System32\dism.exe')).VersionInfo.FileBuildPart
    if ($dismBuild -lt $ImageBuild) {
        throw ("This Windows' DISM is build $dismBuild; the WinPE is build $ImageBuild. DISM cannot service " +
            "a newer image: run this on Windows 11 24H2 or later (build $ImageBuild or newer).")
    }
    Info "host DISM build $dismBuild, WinPE build $ImageBuild"
}

function Export-Wim {
    # /Export-Image appends to an existing file: export into the scratch dir, then move.
    param([string]$Source, [string]$Name)
    $tmp = Join-Path $Work $Name
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force }
    Invoke-Native dism.exe @('/Export-Image', "/SourceImageFile:$Source", '/SourceIndex:1',
        "/DestinationImageFile:$tmp", '/Compress:max')
    $h = Get-WimHeader $tmp
    if ($h.Compression -eq 'LZMS') { throw "$Name came out LZMS-compressed; wimboot cannot read it" }
    $dest = Join-Path $OutDir $Name
    Move-Item -LiteralPath $tmp -Destination $dest -Force
    Info ('{0}: {1}, {2}, boot index {3}' -f $dest, (Format-Size (Get-Item -LiteralPath $dest).Length), $h.Compression, $h.BootIndex)
    $dest
}

# --- main ----------------------------------------------------------------------------------

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin -and -not $ListOnly) {
    throw 'Run this from an elevated PowerShell ("Run as administrator"): DISM needs it to mount the image.'
}

# $PSScriptRoot is empty in Windows PowerShell 5.1's param() defaults
if (-not $OutDir) { $OutDir = Join-Path $PSScriptRoot 'out' }
$Work = [IO.Path]::GetFullPath($Work)
$OutDir = [IO.Path]::GetFullPath($OutDir)
$download = Join-Path $Work 'download'
$mount = Join-Path $Work 'mount'
$script:mounted = $false
$built = @()

function Build-WithPackages {
    # Mount a copy of $Source, add $Packages in order, commit, export as $Name.
    param([string]$Source, [string[]]$Packages, [string]$Name, [switch]$ResetBase)
    $image = Join-Path $Work 'install.wim'
    Copy-Item -LiteralPath $Source -Destination $image -Force
    Set-ItemProperty -LiteralPath $image -Name IsReadOnly -Value $false
    $null = New-Item -ItemType Directory -Force $mount, (Join-Path $Work 'scratch')
    Invoke-Native dism.exe @('/Mount-Image', "/ImageFile:$image", '/Index:1', "/MountDir:$mount")
    $script:mounted = $true
    foreach ($package in $Packages) {
        Invoke-Native dism.exe @('/Add-Package', "/Image:$mount", "/PackagePath:$package")
    }
    Invoke-Native dism.exe @('/Gen-LangINI', "/Image:$mount", "/Distribution:$mount")
    if ($ResetBase) {   # Windows 8 and later only
        Invoke-Native dism.exe @('/Cleanup-Image', "/Image:$mount", '/StartComponentCleanup', '/ResetBase',
            "/ScratchDir:$(Join-Path $Work 'scratch')")
    }
    Invoke-Native dism.exe @('/English', '/Get-Packages', "/Image:$mount") -Quiet |
        ForEach-Object { if ($_ -match '^Package Identity : (.*)$') { Info $Matches[1] } }
    Invoke-Native dism.exe @('/Unmount-Image', "/MountDir:$mount", '/Commit')
    $script:mounted = $false
    Export-Wim $image $Name
}

function Clear-Work([switch]$Downloads) {
    # Removes only what this script puts into $Work (it may be a directory with other files),
    # and $Work itself once it is empty. A mount left over from an aborted run is discarded.
    $ErrorActionPreference = 'Continue'
    if (Test-Path -LiteralPath $mount) {
        & dism.exe /Unmount-Image "/MountDir:$mount" /Discard 2>&1 | Out-Null
        & dism.exe /Cleanup-Wim 2>&1 | Out-Null
    }
    $items = 'ux', 'ux.cab', 'tables', 'files', 'mount', 'scratch', 'install.wim', 'boot.wim', 'winpe-live.wim', 'boot_x86_64.wim'
    if ($Downloads) { $items += 'download' }
    foreach ($item in $items) {
        $path = Join-Path $Work $item
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force -ErrorAction SilentlyContinue }
        if (Test-Path -LiteralPath $path) { Write-Warning "could not remove $path" }
    }
    if ((Test-Path -LiteralPath $Work) -and -not (Get-ChildItem -LiteralPath $Work -Force)) {
        Remove-Item -LiteralPath $Work -Force
    }
}

try {
    Clear-Work
    $null = New-Item -ItemType Directory -Force $OutDir, $download, (Join-Path $Work 'tables'), (Join-Path $Work 'files')
    $volume = Get-Volume -FilePath $Work -ErrorAction SilentlyContinue
    if ($volume) {
        if ($volume.FileSystem -ne 'NTFS') { throw "$Work is on $($volume.FileSystem); DISM needs NTFS for the mount" }
        if ($volume.SizeRemaining -lt 4GB) { throw "$Work has $(Format-Size $volume.SizeRemaining) free; about 4 GB are needed" }
    }

    if ($Kind -eq 'Win7') {
        Step 'Windows 7: WinPE 3.1 from the WAIK SP1 supplement ISO (read in place)'
        $request = [Net.HttpWebRequest]::Create($Win7Iso)
        $request.Method = 'HEAD'
        $response = $request.GetResponse()
        $length = $response.ContentLength
        $response.Close()
        if ($length -ne $Win7IsoSize) { throw "$Win7Iso is $length bytes, expected ${Win7IsoSize}: a different ISO?" }
        $locations = [ordered]@{}
        foreach ($name in $Win7Files.Keys) {
            $locations[$name] = Find-IsoFile $Win7Iso $Win7Files[$name][0]
            Info ('{0,-30} {1} ({2:N0} bytes at {3:N0})' -f $name, $Win7Files[$name][0], $locations[$name].Size, $locations[$name].Offset)
        }
        if ($ListOnly) { return }
        $paths = foreach ($name in $Win7Files.Keys) {
            $path = Join-Path $download $name
            Save-Url $Win7Iso $path $Win7Files[$name][1] $locations[$name].Size $locations[$name].Offset
            $path
        }
        $winpe = $paths[0]
        Info "WinPE build $(Get-WimBuild $winpe)"
        $built += Build-WithPackages $winpe ($paths | Select-Object -Skip 1) 'boot_x86_64.wim'
    } else {
        Step 'ADK WinPE add-on bootstrapper'
        $exe = Join-Path $download 'adkwinpesetup.exe'
        Save-Url $AdkFwlink $exe
        # The bootstrapper is the only download without a hash in the manifest: check its signature
        $signature = Get-AuthenticodeSignature -LiteralPath $exe
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') {
            throw "adkwinpesetup.exe: signature $($signature.Status), signer $($signature.SignerCertificate.Subject)"
        }
        $manifestPath = Expand-BurnUx $exe $Work
        [xml]$manifest = Get-Content -Raw -LiteralPath $manifestPath
        $registration = $manifest.SelectSingleNode("//*[local-name()='Registration']")
        if ($registration) { Info "bundle version $($registration.GetAttribute('Version'))" }
        $payloads = @{}
        foreach ($p in $manifest.SelectNodes("//*[local-name()='Payload']")) {
            $payloads[$p.GetAttribute('FilePath')] = $p
        }
        if (-not $DownloadBase) { $DownloadBase = Find-DownloadBase (Join-Path $Work 'ux') }
        $DownloadBase = $DownloadBase.TrimEnd('/') + '/'

        function Get-Payload([string]$FilePath) {
            $p = $payloads[$FilePath]
            if (-not $p) { throw "the manifest has no payload $FilePath" }
            $url = $DownloadBase + (($FilePath -split '\\' | ForEach-Object { [Uri]::EscapeDataString($_) }) -join '/')
            $path = Join-Path $download (Split-Path -Leaf $FilePath)
            Save-Url $url $path $p.GetAttribute('Hash') ([long]$p.GetAttribute('FileSize'))
            $path
        }

        # Which files are needed, as install-path suffixes below "Windows Preinstallation Environment"
        $wanted = [ordered]@{ 'winpe.wim' = "\$Arch\en-us\winpe.wim" }
        if ($Kind -ne 'Onboard') {
            foreach ($oc in $OptionalComponents) {
                $wanted["$oc.cab"] = "\$Arch\WinPE_OCs\$oc.cab"
                $wanted["${oc}_en-us.cab"] = "\$Arch\WinPE_OCs\en-us\${oc}_en-us.cab"
            }
        }

        Step 'MSI tables (which cabinet holds which file)'
        # The MSIs are small (cabinets are external); read all of the chain's and look the files up.
        $found = @{}
        $msiFiles = @($payloads.Keys | Where-Object { $_ -like 'Installers\*.msi' } | Sort-Object)
        foreach ($msiPath in $msiFiles) {
            $msi = Get-Payload $msiPath
            $hasWim = $false
            foreach ($f in Get-MsiFiles $msi (Join-Path $Work 'tables')) {
                if ($f.Path.EndsWith($wanted['winpe.wim'], [StringComparison]::OrdinalIgnoreCase)) { $hasWim = $true }
                foreach ($name in @($wanted.Keys)) {
                    if (-not $found.ContainsKey($name) -and $f.Path.EndsWith($wanted[$name], [StringComparison]::OrdinalIgnoreCase)) {
                        $found[$name] = [pscustomobject]@{ Key = $f.Key; Cabinet = $f.Cabinet; Size = $f.Size; Path = $f.Path; Msi = Split-Path -Leaf $msiPath }
                    }
                }
            }
            if ($hasWim) {
                # ProductVersion 10.1.<build>.<rev>: check the host's DISM before downloading the cabinets
                $property = (Read-MsiTables $msi (Join-Path $Work 'tables') @('Property'))['Property']
                $version = @($property | Where-Object { $_[0] -eq 'ProductVersion' })[0][1]
                Info "WinPE MSI version $version"
                if (-not $ListOnly) { Assert-Dism ([int]($version -split '\.')[2]) }
            }
            if (-not $KeepDownloads) { Remove-Item -LiteralPath $msi -Force }
        }
        $missing = @($wanted.Keys | Where-Object { -not $found.ContainsKey($_) })
        if ($missing) { throw "not in any of the bundle's MSIs: $($missing -join ', ')" }
        foreach ($name in $wanted.Keys) {
            $f = $found[$name]
            Info ('{0,-30} {1} in {2} ({3})' -f $name, $f.Key, $f.Cabinet, $f.Msi)
            if ($ListOnly) { Info "                               $($f.Path)" }
        }
        $cabinets = @($found.Values | ForEach-Object { $_.Cabinet } | Sort-Object -Unique)
        $total = 0L
        foreach ($c in $cabinets) {
            if ($c.StartsWith('#')) { throw "$c is embedded in its MSI; not supported" }
            $total += [long]$payloads["Installers\$c"].GetAttribute('FileSize')
        }
        Info "cabinets to download: $($cabinets.Count), $(Format-Size $total)"
        if ($ListOnly) { return }

        Step 'Cabinets'
        $files = Join-Path $Work 'files'
        foreach ($c in $cabinets) {
            $cab = Get-Payload "Installers\$c"
            foreach ($name in @($found.Keys | Where-Object { $found[$_].Cabinet -eq $c })) {
                $key = $found[$name].Key
                $null = Invoke-Native expand.exe @("-F:$key", $cab, $files) -Quiet
                $extracted = Join-Path $files $key
                if (-not (Test-Path -LiteralPath $extracted)) { throw "expand did not extract $key from $c" }
                Move-Item -LiteralPath $extracted -Destination (Join-Path $files $name) -Force
            }
            if (-not $KeepDownloads) { Remove-Item -LiteralPath $cab -Force }
        }
        $winpe = Join-Path $files 'winpe.wim'
        Assert-Dism (Get-WimBuild $winpe)

        if ($Kind -ne 'Install') {
            Step 'Onboarding WinPE (stock winpe.wim)'
            $built += Export-Wim $winpe 'winpe-live.wim'
        }

        if ($Kind -ne 'Onboard') {
            Step 'Install WinPE (winpe.wim + optional components)'
            $packages = foreach ($oc in $OptionalComponents) { Join-Path $files "$oc.cab"; Join-Path $files "${oc}_en-us.cab" }
            $built += Build-WithPackages $winpe $packages 'boot.wim' -ResetBase
        }
    }
} finally {
    if ($script:mounted) {
        Write-Warning 'discarding the mounted image'
        try {
            Invoke-Native dism.exe @('/Unmount-Image', "/MountDir:$mount", '/Discard')
            Invoke-Native dism.exe @('/Cleanup-Wim')
        } catch { Write-Warning $_ }
    }
    Clear-Work -Downloads:(-not $KeepDownloads)
}

if ($built) {
    Step 'Done'
    $serve = @{ 'boot.wim' = '/srv/pxe/win/win11/boot.wim'; 'winpe-live.wim' = '/srv/winlive/http/onboard/winpe-live.wim'
        'boot_x86_64.wim' = '/srv/pxe/win/win7/boot_x86_64.wim' }
    foreach ($b in $built) { Info "$b -> server: $($serve[(Split-Path -Leaf $b)])" }
}
