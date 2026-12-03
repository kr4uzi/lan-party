<?php
// The captive portal: which devices are through, the rules, and the join code a second
// device signs in with. README.md, "Captive portal", explains the design.

require_once __DIR__ . '/db.php';

const DEFAULT_RULES = "Don't do stupid shit, please. Thanks!";
const JOIN_WINDOW   = 600;                                // a join code lasts 10-20 minutes
const JOIN_ALPHABET = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'; // Crockford's base32: no I L O U

/**
 * The MAC behind a client address, from the kernel's neighbour table (IPv4 and IPv6
 * alike). It is in there: the client has just talked to us. Null for anything not on the
 * LAN (the server itself, a routed address).
 */
function mac_of(string $addr): ?string
{
    if (!filter_var($addr, FILTER_VALIDATE_IP)) {
        return null;
    }
    $out = [];
    exec('ip neigh show to ' . escapeshellarg($addr) . ' 2>/dev/null', $out);
    foreach ($out as $line) {
        if (preg_match('/\blladdr ([0-9a-f]{2}(?::[0-9a-f]{2}){5})\b/i', $line, $m)) {
            return strtolower($m[1]);
        }
    }
    return null;
}

/**
 * An explicit sign-in on this device (registering, the join code, name and password): it
 * is this user's from now on, even if it was someone else's, and the captive check lets
 * it through. Only these record a MAC. A cookie never does: an old cookie would take a
 * handed-over device back, or bring back one the admin removed.
 */
function learn_mac(int $uid, string $addr): void
{
    $mac = mac_of($addr);
    if ($mac === null) {
        return;
    }
    // a new owner does not inherit the admin's unlock or label
    q("INSERT INTO macs (mac, user_id, last_ip) VALUES (?, ?, ?)
       ON CONFLICT(mac) DO UPDATE SET
           unlocked = CASE WHEN macs.user_id = excluded.user_id THEN macs.unlocked ELSE 0 END,
           label = CASE WHEN macs.user_id = excluded.user_id THEN macs.label ELSE '' END,
           user_id = excluded.user_id, last_ip = excluded.last_ip, last_seen = CURRENT_TIMESTAMP",
      [$mac, $uid, $addr]);
}

/** A cookie on the owner's device: when and where it was last seen (the Devices dialog). */
function touch_mac(int $uid, string $addr): void
{
    $mac = mac_of($addr);
    if ($mac !== null) {
        q('UPDATE macs SET last_ip = ?, last_seen = CURRENT_TIMESTAMP WHERE mac = ? AND user_id = ?',
          [$addr, $mac, $uid]);
    }
}

/** The user who signed in on this device last, or null. */
function mac_user(string $addr): ?array
{
    $mac = mac_of($addr);
    return $mac === null ? null
        : one('SELECT u.* FROM macs m JOIN users u ON u.id = m.user_id WHERE m.mac = ?', [$mac]);
}

function seats_exist(): bool
{
    return one("SELECT 1 FROM slots WHERE kind = 'seat' LIMIT 1") !== null;
}

/** What the user still has to do before their devices are through: [] when nothing. */
function missing_steps(array $user): array
{
    if ((int) $user['is_admin'] === 1) {
        return [];   // the admin wrote the rules and sits at the server slot
    }
    $todo = [];
    if (seats_exist() && !one('SELECT 1 FROM slots WHERE user_id = ?', [$user['id']])) {
        $todo[] = 'seat';
    }
    if (empty($user['agreed_at'])) {
        $todo[] = 'rules';
    }
    return $todo;
}

/**
 * The captive check: has someone who has finished registering signed in on this device,
 * or has the admin let it through? In WAN mode "all" every device is: its internet works
 * anyway, and a sign-in window would only claim otherwise (iOS may then use mobile data).
 */
function device_through(string $addr): bool
{
    if (wan_mode() === 'all') {
        return true;
    }
    $mac = mac_of($addr);
    $row = $mac === null ? null
        : one('SELECT u.*, m.unlocked FROM macs m JOIN users u ON u.id = m.user_id WHERE m.mac = ?', [$mac]);
    return $row !== null && ((int) $row['unlocked'] === 1 || missing_steps($row) === []);
}

// --- the internet (phase 2): which devices may reach it, kept in the firewall with
// lanparty-captive-ctl (230-captive-portal.md)

const WAN_MODES = [
    'all'      => 'everyone, registered or not',
    'register' => 'devices someone registered on, and those the admin lets through',
    'explicit' => 'only devices the admin lets through',
];

function wan_mode(): string
{
    $row = one("SELECT value FROM settings WHERE key = 'wan'");
    return $row && isset(WAN_MODES[$row['value']]) ? $row['value'] : 'register';
}

function wan_set(string $mode): bool
{
    if (!isset(WAN_MODES[$mode])) {
        return false;
    }
    q("INSERT INTO settings (key, value) VALUES ('wan', ?)
       ON CONFLICT(key) DO UPDATE SET value = excluded.value", [$mode]);
    return true;
}

/**
 * What the firewall needs: the mode, and the MACs that are through, sorted. The list is kept
 * in mode "all" too (the firewall is simply open then), so that closing again finds the
 * same devices already in it: registered ones and the ones the admin lets through.
 */
function internet_state(): array
{
    $mode = wan_mode();
    $macs = [];
    foreach (all('SELECT u.*, m.mac, m.unlocked FROM macs m JOIN users u ON u.id = m.user_id') as $r) {
        if ((int) $r['unlocked'] === 1 || ($mode !== 'explicit' && missing_steps($r) === [])) {
            $macs[] = $r['mac'];
        }
    }
    sort($macs);
    return [$mode, $macs];
}

/** lanparty-captive-ctl (230-captive-portal.md), or '' where the doc is not applied. */
function internet_ctl(): string
{
    return getenv('PORTAL_INTERNET_CTL') ?: (is_executable('/usr/local/sbin/lanparty-captive-ctl')
        ? 'sudo -n /usr/local/sbin/lanparty-captive-ctl' : '');
}

/**
 * What the firewall has right now: [closed, MACs], or null without a firewall to ask. For
 * the Devices dialog, which shows the firewall's truth, not what the portal expects.
 */
function internet_firewall(bool $again = false): ?array
{
    static $fw = false;   // asked once per request
    if ($fw !== false && !$again) {
        return $fw;
    }
    $fw = null;
    $ctl = internet_ctl();
    if ($ctl !== '') {
        exec($ctl . ' list 2>/dev/null', $out, $rc);
        if ($rc === 0 && $out) {
            $closed = array_shift($out) !== 'open';
            $fw = [$closed, array_values(preg_grep('/^[0-9a-f]{2}(:[0-9a-f]{2}){5}$/', $out))];
        }
    }
    return $fw;
}

/**
 * Brings the firewall to the portal's list, one change at a time, in an order that never
 * cuts off a device that stays through: the new MACs first, then the gate, then the MACs
 * that go. (Closing with the list already in place; opening before anyone is removed.)
 */
function internet_apply(): bool
{
    $ctl = internet_ctl();
    $fw = internet_firewall(true);
    if ($fw === null) {
        error_log('portal: lanparty-captive-ctl list failed');
        return false;
    }
    [$closed, $have] = $fw;
    [$mode, $want] = internet_state();
    $steps = [];
    foreach (array_diff($want, $have) as $mac) {
        $steps[] = 'add ' . escapeshellarg($mac);
    }
    if ($mode === 'all' && $closed) {
        $steps[] = 'open';
    } elseif ($mode !== 'all' && !$closed) {
        $steps[] = 'close';
    }
    foreach (array_diff($have, $want) as $mac) {
        $steps[] = 'remove ' . escapeshellarg($mac);
    }
    foreach ($steps as $step) {
        exec($ctl . ' ' . $step . ' 2>&1', $out, $rc);
        if ($rc !== 0) {
            error_log("portal: lanparty-captive-ctl $step failed: " . implode(' | ', $out));
            return false;
        }
    }
    return true;
}

/**
 * Runs once at the end of every request that wrote to the database. If that changed who
 * reaches the internet, the firewall is changed right away, in time for the device's next
 * connectivity check. data/internet.state is the list applied last. A reload of the
 * firewall needs nothing from here: it loads the state from the script's file.
 * $force (admin.php firewall): compare with the firewall even when nothing changed here.
 */
function internet_sync_if_changed(bool $force = false): bool
{
    if (!$force && (int) one('SELECT total_changes() AS n')['n'] === 0) {
        return true;
    }
    if (internet_ctl() === '') {
        return !$force;   // 230-captive-portal.md is not applied: no firewall to keep in step
    }
    // One at a time, from reading the list to writing it down: two requests interleaving
    // their changes could leave the older list in the firewall, and no request would
    // change it again. Each one reads the list under the lock, so a change that lands
    // meanwhile is applied by its own request, next in line.
    $lock = fopen(PORTAL_DATA . '/internet.lock', 'c');
    if ($lock === false || !flock($lock, LOCK_EX)) {
        error_log('portal: cannot lock ' . PORTAL_DATA . '/internet.lock');
        return false;
    }
    try {
        [$mode, $macs] = internet_state();
        $state = $mode . "\n" . implode("\n", $macs) . "\n";
        $file = PORTAL_DATA . '/internet.state';
        if (!$force && @file_get_contents($file) === $state) {
            return true;
        }
        if (internet_apply()) {
            file_put_contents($file, $state);
            return true;
        }
        @unlink($file);   // unknown now: the next change compares with the firewall for sure
        return false;
    } finally {
        flock($lock, LOCK_UN);
        fclose($lock);
    }
}

if (PHP_SAPI !== 'cli') {
    register_shutdown_function('internet_sync_if_changed');
}

/** The devices on the LAN now (dnsmasq's IPv4 leases), and every device someone has, for the admin. */
function devices_list(): array
{
    $list = [];
    $leases = getenv('PORTAL_LEASES') ?: '/var/lib/misc/dnsmasq.leases';
    foreach (@file($leases, FILE_IGNORE_NEW_LINES) ?: [] as $line) {
        // <expiry> <mac> <ip> <hostname or *> <client id>; IPv6 lines carry no MAC
        $f = preg_split('/\s+/', trim($line));
        if (count($f) >= 4 && preg_match('/^[0-9a-f]{2}(:[0-9a-f]{2}){5}$/i', $f[1])) {
            $mac = strtolower($f[1]);
            $list[$mac] = ['mac' => $mac, 'ip' => $f[2], 'host' => $f[3] === '*' ? '' : $f[3]];
        }
    }
    [$mode, $online] = internet_state();   // what should be
    $fw = internet_firewall();             // what is
    foreach (all('SELECT u.*, m.mac, m.last_ip, m.label, m.unlocked FROM macs m JOIN users u ON u.id = m.user_id') as $r) {
        $list[$r['mac']] = ($list[$r['mac']] ?? ['mac' => $r['mac'], 'ip' => $r['last_ip'], 'host' => '']) + [
            'user_id'    => (int) $r['id'],
            'user'       => $r['name'],
            'label'      => $r['label'],
            'unlocked'   => (int) $r['unlocked'] === 1,
            'registered' => missing_steps($r) === [],
        ];
    }
    foreach ($list as &$d) {
        $d += ['user_id' => 0, 'user' => '', 'label' => '', 'unlocked' => false, 'registered' => false];
        $d['want'] = $mode === 'all' || in_array($d['mac'], $online, true);
        $d['internet'] = $fw === null ? $d['want'] : (!$fw[0] || in_array($d['mac'], $fw[1], true));   // [closed, MACs]
    }
    unset($d);
    usort($list, fn ($a, $b) => [$a['user'] === '', $a['host'], $a['mac']] <=> [$b['user'] === '', $b['host'], $b['mac']]);
    return $list;
}

/** The admin gives a device to someone (to themselves, for a NAS) and lets it through or not. */
function device_set(string $mac, int $uid, string $label, bool $unlocked): bool
{
    $mac = strtolower(trim($mac));
    if (!preg_match('/^[0-9a-f]{2}(:[0-9a-f]{2}){5}$/', $mac) || !one('SELECT 1 FROM users WHERE id = ?', [$uid])) {
        return false;
    }
    q('INSERT INTO macs (mac, user_id, label, unlocked) VALUES (?, ?, ?, ?)
       ON CONFLICT(mac) DO UPDATE SET user_id = excluded.user_id, label = excluded.label,
                                      unlocked = excluded.unlocked',
      [$mac, $uid, mb_substr(trim($label), 0, 40), $unlocked ? 1 : 0]);
    return true;
}

/** Forget a device: captive and offline again, until someone registers on it. */
function device_remove(string $mac): void
{
    q('DELETE FROM macs WHERE mac = ?', [strtolower(trim($mac))]);
}

/** Take a free seat; false if it is taken (or no seat). One seat per person. */
function take_seat(int $uid, int $slot_id): bool
{
    $ok = q("UPDATE slots SET user_id = ? WHERE id = ? AND kind = 'seat' AND user_id IS NULL",
            [$uid, $slot_id])->rowCount() === 1;
    if ($ok) {
        q('UPDATE slots SET user_id = NULL WHERE user_id = ? AND id <> ?', [$uid, $slot_id]);
        bump_revision();
    }
    return $ok;
}

function agree(int $uid): void
{
    q('UPDATE users SET agreed_at = CURRENT_TIMESTAMP WHERE id = ? AND agreed_at IS NULL', [$uid]);
}

function rules_text(): string
{
    $row = one("SELECT value FROM settings WHERE key = 'rules'");
    return $row ? $row['value'] : DEFAULT_RULES;
}

function rules_set(string $text): void
{
    q("INSERT INTO settings (key, value) VALUES ('rules', ?)
       ON CONFLICT(key) DO UPDATE SET value = excluded.value", [$text]);
}

/** Free seats for the seat picker; occupied ones are shown, without names. */
function seat_choices(): array
{
    return all("SELECT id, label, x, y, w, h, user_id IS NULL AS free
                FROM slots WHERE kind = 'seat' ORDER BY label COLLATE NOCASE, id");
}

// --- join codes. Nothing is stored: a code is an HMAC of the user and the current
// ten-minute window under a key in data/, so the server recomputes it to check one.

function join_key(): string
{
    $file = PORTAL_DATA . '/join.key';
    $key = @file_get_contents($file);
    if ($key === false || strlen($key) !== 32) {
        $key = random_bytes(32);
        $tmp = $file . '.' . getmypid();
        file_put_contents($tmp, $key);
        chmod($tmp, 0600);
        rename($tmp, $file);   // two first requests at once: one key wins, both read it
        $key = file_get_contents($file);
    }
    return $key;
}

/** 8 characters (40 bits), shown as XXXX-XXXX. */
function join_code(int $uid, ?int $window = null): string
{
    $window ??= intdiv(time(), JOIN_WINDOW);
    $mac = hash_hmac('sha256', "join:$uid:$window", join_key(), true);
    $bits = '';
    foreach (str_split(substr($mac, 0, 5)) as $byte) {
        $bits .= str_pad(decbin(ord($byte)), 8, '0', STR_PAD_LEFT);
    }
    $code = '';
    foreach (str_split($bits, 5) as $chunk) {
        $code .= JOIN_ALPHABET[bindec($chunk)];
    }
    return substr($code, 0, 4) . '-' . substr($code, 4);
}

/**
 * The user a typed code belongs to (this window or the previous one), or null. Never an
 * admin: their code would be on the screen whenever they use the side door at a guest's
 * seat, and anyone reading it could become the admin. Their other devices use the password.
 */
function join_lookup(string $typed): ?array
{
    // forgiving input: any case, any separators, O for 0 and I/L for 1
    $c = strtr(strtoupper(preg_replace('/[^0-9a-z]/i', '', $typed)), 'OIL', '011');
    if (strlen($c) !== 8) {
        return null;
    }
    $c = substr($c, 0, 4) . '-' . substr($c, 4);
    $now = intdiv(time(), JOIN_WINDOW);
    foreach (all('SELECT * FROM users WHERE is_admin = 0') as $user) {
        foreach ([$now, $now - 1] as $w) {
            if (hash_equals(join_code((int) $user['id'], $w), $c)) {
                return $user;
            }
        }
    }
    return null;
}

// --- the operating systems' connectivity checks (captive.php)

/**
 * What each check expects when the network is open, by host name. These names resolve to
 * the server on the LAN (230-captive-portal.md); any other answer, here a redirect to the
 * portal, makes the device show its sign-in window.
 */
function probe_success(string $host, string $path): array
{
    $host = strtolower(preg_replace('/:\d+$/', '', $host));
    return match ($host) {
        'captive.apple.com'
            => [200, 'text/html', '<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>'],
        'www.msftconnecttest.com'
            => [200, 'text/plain', 'Microsoft Connect Test'],
        'www.msftncsi.com'
            => [200, 'text/plain', 'Microsoft NCSI'],
        'detectportal.firefox.com' => str_starts_with($path, '/canonical.html')
            ? [200, 'text/html', '<meta http-equiv="refresh" content="0;url=https://support.mozilla.org/kb/captive-portal"/>']
            : [200, 'text/plain', "success\n"],
        'nmcheck.gnome.org'
            => [200, 'text/plain', "NetworkManager is online\n"],
        // Android (generate_204 on all of these), Ubuntu's NetworkManager
        default => [204, '', ''],
    };
}
