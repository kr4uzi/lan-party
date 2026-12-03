<?php header("Content-Type: text/dos"); ?>
@echo off
setlocal enableextensions
TITLE Windows Setup Initialization...

<?php
function dieWithPause($message) {
  foreach (preg_split('/\r\n|\r|\n/', $message) as $line) {
      if ($line !== '') {
          echo("echo " . $line . "\r\n");
      }
  }

  die("pause\r\n");
}

$config = require 'config.php';
require_once 'windrv.php';

$installWim = $_GET['install-wim'] ?? '';
if (empty($installWim)) {
  dieWithPause("install-wim parameter is empty");
} else {
  $installWim = str_replace('/', '\\', $installWim);
}

$unattend = $_GET['unattend'] ?? '';
if (!empty($unattend)) {
  $unattend = str_replace('/', '\\', $unattend);
}

// liveboot (442-liveboot-menu.md): the target is an iSCSI disk from iPXE's iBFT, which
// Windows connects only after wpeinit has started the network; Setup must wait for it
$waitDisk = ($_GET['wait-disk'] ?? '') === '1';

// parse query string where params can appear multiple times
$queryString = $_SERVER['QUERY_STRING'] ?? '';
$pairs = array_filter(explode('&', $queryString));
$data = [];
foreach ($pairs as $pair) {
    list($key, $value) = explode('=', $pair);
    if (!isset($data[$key])) $data[$key] = array();
    array_push($data[$key], urldecode($value));
}

$bootTargets = $data["boot-driver-target"] ?? [];
$installTargets = $data["install-driver-target"] ?? [];
$targets = array_unique(array_merge($bootTargets, $installTargets));

$target2inf = [];
if (!empty($targets)) {
  // path of the INF inside of each driver package (download.php?target=<id>, injected by menu.php)
  [$response, $error] = windrvApi($config, ["action" => "targets", "id" => array_values($targets)]);
  if ($error) {
    dieWithPause($error);
  }

  foreach ($targets as $target) {
    $match = $response["targets"][$target] ?? null;
    if (!$match) {
      dieWithPause("Unknown Driver Target with ID={$target}");
    }

    $fileBase = "ipxe-driver-target-{$target}";
    echo("mkdir X:\\{$fileBase}\r\n");
    echo("expand {$fileBase}.cab -F:* X:\\{$fileBase} >nul\r\n");
    $target2inf[$target] = "X:\\{$fileBase}\\" . str_replace('/', '\\', $match['inf']);
  }
}

foreach ($bootTargets as $target) {
  echo("drvload {$target2inf[$target]} >nul\r\n");
}
?>

echo Initializing ...
wpeinit WaitForNetwork

echo Checking Network connection ...
ping <?php echo($_SERVER['HTTP_HOST']); ?> /n 1 >nul 2>&1 || GOTO :NETWORKERROR

:: samba slow cleanup will cause the mount to fail (if using default configuration)
:: see README.md for fix
set /p="Mounting network drive ..." <nul

:MOUNTSMB
net use Y: \\<?php echo($_SERVER['HTTP_HOST']); ?>\pxe /USER:pxe pxe >nul 2>&1 && GOTO :INSTALL
set /p="." <nul
ping 127.0.0.1 -n 6 >nul
GOTO :MOUNTSMB

:: https://learn.microsoft.com/en-gb/windows-hardware/manufacture/desktop/windows-setup-command-line-options
:: - /InstallFrom needed to be be used with as below
:: - /InstallDrivers parameter wasn't accepted at all
:: - X:\setup.exe some check which displays a popup, therefore we use X:\sources\setup.exe

:INSTALL
echo.
<?php if ($waitDisk): ?>
set /p="Waiting for the disk ..." <nul
echo list disk> X:\ipxe-disks.txt
set /a tries=0

:WAITDISK
diskpart /s X:\ipxe-disks.txt | find "Disk 0" >nul && GOTO :DISKFOUND
set /a tries+=1
if %tries% geq 24 GOTO :NODISK
set /p="." <nul
ping 127.0.0.1 -n 6 >nul
GOTO :WAITDISK

:DISKFOUND
echo.
<?php endif; ?>
echo Starting setup ...

<?php
if ($unattend) {
  echo("X:\\sources\\setup.exe /noreboot /InstallFrom:Y:\\win\\{$installWim} /unattend:Y:\\win\\{$unattend} || GOTO :CLEANUP\r\n");
} else {
  echo("X:\\sources\\setup.exe /noreboot /InstallFrom:Y:\\win\\{$installWim} || GOTO :CLEANUP\r\n");
}
?>

for /f "tokens=2 delims==" %%a in ('bcdedit /enum {default} ^| find "osdevice"') do set TARGETDRIVE=%%a
if "%TARGETDRIVE%"=="" GOTO :INSTALLNOTFOUND
:: osdevice is "partition=C:", keep the drive letter only
set TARGETDRIVE=%TARGETDRIVE:~0,1%
echo target %TARGETDRIVE%:

<?php
if (!empty($installTargets)) {
  echo("echo Installing driver(s) ...\r\n");

  foreach ($installTargets as $target) {
    echo("dism /Image:%TARGETDRIVE%:\\ /Add-Driver /Driver:{$target2inf[$target]} >nul 2>&1\r\n");
  }
}
?>

:CLEANUP
echo Unmounting network drive ...
net use Y: /delete >nul
goto :EOF

:INSTALLNOTFOUND
echo [!]
echo [!] ERROR: Unable to detect windows partition for automatic driver installation
echo [!]
echo [!] Please manually install the driver:
echo [!] 1.) Make sure the partition is mounted:
echo [!]     diskpart > list disk > select disk ? > list volume > select volume ? > assign letter=?
echo [!] 2.) Copy the driver file from the network drive:
echo [!]     You can use notepad's "Open File" dialog to copy files
echo [!]     notepad > File > Open
echo [!]
echo [!] Enter EXIT or hit CTRL+C to exit
echo [!]
pause
cmd.exe
GOTO :CLEANUP

<?php if ($waitDisk): ?>
:NODISK
echo.
echo [!]
echo [!] ERROR: No disk after 2 minutes
echo [!]
echo [!] The iSCSI disk from iPXE did not appear (see 442-liveboot-menu.md).
echo [!] Enter EXIT to unmount the network drive and reboot
echo [!]
cmd.exe
GOTO :CLEANUP

<?php endif; ?>
:NETWORKERROR
echo [!]
echo [!] ERROR: No Network Connection
echo [!]
echo [!] No or unsuccessfull network driver installation or no network connection!
echo [!]
echo [!] Press any key to reboot
echo [!]
pause
GOTO :EOF