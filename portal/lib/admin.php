<?php
// CLI only: there is no web path to creating the first admin, on purpose.
//   php lib/admin.php create-admin <name>
//   php lib/admin.php passwd <name>
//   php lib/admin.php list
//   php lib/admin.php delete <name>   a user, with their devices; frees their seat
//   php lib/admin.php internet   the WAN mode, then the MACs that are through
//   php lib/admin.php firewall   brings the firewall to that list (lanparty-captive-ctl),
//                                whatever it has now; as www-data, for sudo

if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit;
}

require_once __DIR__ . '/db.php';
require_once __DIR__ . '/captive.php';

function prompt_password(): string
{
    if (function_exists('readline')) {
        echo 'Password: ';
        system('stty -echo 2>/dev/null');
        $p = trim((string) fgets(STDIN));
        system('stty echo 2>/dev/null');
        echo "\n";
        return $p;
    }
    return trim((string) fgets(STDIN));
}

$cmd  = $argv[1] ?? '';
$name = $argv[2] ?? '';

switch ($cmd) {
    case 'create-admin':
    case 'create-user':
        if ($name === '') {
            fwrite(STDERR, "usage: php lib/admin.php $cmd <name>\n");
            exit(1);
        }
        $pass = prompt_password();
        if (strlen($pass) < 4) {
            fwrite(STDERR, "password too short\n");
            exit(1);
        }
        $admin = $cmd === 'create-admin' ? 1 : 0;
        q('INSERT INTO users (name, pass_hash, is_admin) VALUES (?, ?, ?)',
          [$name, password_hash($pass, PASSWORD_DEFAULT), $admin]);
        echo "created $name" . ($admin ? " (admin)\n" : "\n");
        break;

    case 'passwd':
        if ($name === '') {
            fwrite(STDERR, "usage: php lib/admin.php passwd <name>\n");
            exit(1);
        }
        $pass = prompt_password();
        q('UPDATE users SET pass_hash = ? WHERE name = ?',
          [password_hash($pass, PASSWORD_DEFAULT), $name]);
        echo "password set for $name\n";
        break;

    case 'delete':   // e.g. accounts someone registered only to take seats
        if ($name === '') {
            fwrite(STDERR, "usage: php lib/admin.php delete <name>\n");
            exit(1);
        }
        $n = q('DELETE FROM users WHERE name = ? AND is_admin = 0', [$name])->rowCount();
        if ($n) {
            bump_revision();             // their seat is free on every open board
            internet_sync_if_changed();  // and their devices are off the internet
        }
        echo $n ? "deleted $name\n" : "no such user (admins are not deleted)\n";
        break;

    case 'list':
        foreach (all('SELECT id, name, is_admin FROM users ORDER BY id') as $u) {
            printf("%3d  %-20s %s\n", $u['id'], $u['name'], $u['is_admin'] ? 'admin' : '');
        }
        break;

    case 'internet':
        [$mode, $macs] = internet_state();
        echo $mode, "\n";
        foreach ($macs as $mac) {
            echo $mac, "\n";
        }
        break;

    case 'firewall':
        if (internet_ctl() === '') {
            fwrite(STDERR, "no lanparty-captive-ctl (230-captive-portal.md)\n");
            exit(1);
        }
        if (!internet_sync_if_changed(true)) {
            fwrite(STDERR, "the firewall could not be changed: see the log above\n");
            exit(1);
        }
        [$closed, $macs] = internet_firewall();
        echo ($closed ? 'closed' : 'open'), ', ', count($macs), " devices through\n";
        break;

    default:
        fwrite(STDERR, "commands: create-admin <name> | create-user <name> | passwd <name> | list | delete <name> | internet | firewall\n");
        exit(1);
}
