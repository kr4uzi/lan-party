<?php
// Identification. Deliberately NO PHP sessions: session_start() takes an exclusive lock
// on the session file for the life of a request, and events.php holds a request open for
// a minute at a time -- which would block every other request from the same browser. A
// device cookie is the identity, and CSRF uses double-submit instead.

require_once __DIR__ . '/db.php';
require_once __DIR__ . '/captive.php';

const COOKIE_DEVICE = 'portal_device';
const COOKIE_CSRF   = 'portal_csrf';
const COOKIE_OWNER  = 'portal_owner';   // set aside by a side door sign-in
const COOKIE_DAYS   = 30;

function client_addr(): string
{
    $a = $_SERVER['REMOTE_ADDR'] ?? '';
    // ::ffff:10.10.0.5 and 10.10.0.5 are the same machine reached over a v6 socket.
    // Store one form or a slot collects both and matching gets confusing.
    if (stripos($a, '::ffff:') === 0) {
        $v4 = substr($a, 7);
        if (filter_var($v4, FILTER_VALIDATE_IP, FILTER_FLAG_IPV4)) {
            return $v4;
        }
    }
    return $a;
}

function cookie_set(string $name, string $value, bool $http_only): void
{
    setcookie($name, $value, [
        'expires'  => time() + COOKIE_DAYS * 86400,
        'path'     => '/',
        'httponly' => $http_only,
        'samesite' => 'Lax',
        // Set over HTTPS (https://<public name>/): never sent over plain HTTP, where another
        // network's server could have the name's address. Plain HTTP (http://lanparty/, the
        // thin clients) cannot use Secure cookies at all.
        'secure'   => !empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off',
    ]);
}

/**
 * A cookie: the device's own, or a side door's (README.md, "How people are identified").
 * Never the MAC: anyone on the LAN can copy one, so it only answers the captive check and
 * fills in the name on the welcome page (device_owner()).
 */
function current_user(): ?array
{
    $addr  = client_addr();
    $token = $_COOKIE[COOKIE_DEVICE] ?? '';
    if ($token === '') {
        return null;
    }
    $user = one(
        'SELECT u.*, d.side_door FROM devices d JOIN users u ON u.id = d.user_id
         WHERE d.token_hash = ?',
        [hash('sha256', $token)]
    );
    if (!$user) {
        return null;
    }
    q('UPDATE devices SET last_seen = CURRENT_TIMESTAMP, last_ip = ?
       WHERE token_hash = ?', [$addr, hash('sha256', $token)]);
    if ((int) $user['is_admin'] === 1) {
        pin_admin_to_server((int) $user['id']);
    }
    touch_presence((int) $user['id'], $addr);
    if ((int) $user['side_door'] === 0) {
        // a side door leaves the device to its owner (login.php)
        learn_addr((int) $user['id'], $addr);
        learn_mac((int) $user['id'], $addr, false);   // never takes it from someone
    }
    return $user;
}

/** Whose this device is, by its MAC: for the welcome page's "welcome back", not a sign-in. */
function device_owner(): ?array
{
    return mac_user(client_addr());
}

/**
 * Name and password. Without $side_door this device becomes theirs; through the side door
 * (login.php) only this browser is signed in, until it signs out there.
 */
function login(string $name, string $pass, bool $side_door = false): ?array
{
    $user = one('SELECT * FROM users WHERE name = ?', [trim($name)]);
    if (!$user || !password_verify($pass, $user['pass_hash'])) {
        return null;
    }
    $addr = client_addr();
    if ($side_door) {
        set_aside_owner();
    } else {
        forget_cookie(COOKIE_OWNER);   // this browser is theirs now: nobody to bring back
    }
    bind_device((int) $user['id'], $addr, $side_door);
    if ((int) $user['is_admin'] === 1) {
        pin_admin_to_server((int) $user['id']);
    }
    if ($side_door) {
        touch_presence((int) $user['id'], $addr);
    } else {
        claim_slot((int) $user['id'], $addr);
        signed_in($user);
    }
    return $user;
}

/**
 * Before a side door sign-in: keep this browser's own cookie aside, for its sign-out to
 * put back. A side door replacing a side door is simply dropped.
 */
function set_aside_owner(): void
{
    $token = $_COOKIE[COOKIE_DEVICE] ?? '';
    if ($token === '') {
        return;
    }
    $row = one('SELECT side_door FROM devices WHERE token_hash = ?', [hash('sha256', $token)]);
    if ($row && (int) $row['side_door'] === 1) {
        q('DELETE FROM devices WHERE token_hash = ?', [hash('sha256', $token)]);
    } elseif ($row) {
        cookie_set(COOKIE_OWNER, $token, true);
    }
}

function forget_cookie(string $name): void
{
    if (isset($_COOKIE[$name])) {
        setcookie($name, '', ['expires' => 1, 'path' => '/']);
        unset($_COOKIE[$name]);
    }
}

/** This device is the user's: its MAC (the captive check, the firewall) and its address. */
function signed_in(array $user): void
{
    $addr = client_addr();
    learn_addr((int) $user['id'], $addr);
    learn_mac((int) $user['id'], $addr);
    touch_presence((int) $user['id'], $addr);
}

/** Self-registration: name, password, a free seat (if there are seats) and the rules. */
function register(string $name, string $pass, int $slot_id): array|string
{
    $name = trim($name);
    if ($name === '' || mb_strlen($name) > 40) {
        return 'a name is required (at most 40 characters)';
    }
    if (strlen($pass) < 4) {
        return 'the password needs at least 4 characters';
    }
    $hash = password_hash($pass, PASSWORD_DEFAULT);   // slow: not while holding the lock
    $addr = client_addr();
    $mac  = mac_of($addr);
    // IMMEDIATE takes the write lock before the first read. A deferred transaction reads
    // first, and when another registration commits in between, its snapshot is stale and
    // SQLite refuses the write ("database is locked") instead of waiting.
    db()->exec('BEGIN IMMEDIATE');
    try {
        // One person per device, checked and taken under the lock: otherwise one machine
        // could register name after name, at once, and take every free seat
        $owner = $mac === null ? null
            : one('SELECT u.name FROM macs m JOIN users u ON u.id = m.user_id WHERE m.mac = ?', [$mac]);
        if ($owner) {
            db()->exec('ROLLBACK');
            return "this device is {$owner['name']}'s already: sign in, or register on your own device";
        }
        if (one('SELECT id FROM users WHERE name = ?', [$name])) {
            db()->exec('ROLLBACK');
            return 'that name is taken';
        }
        $seats = seats_exist();
        if ($seats && !one("SELECT 1 FROM slots WHERE id = ? AND kind = 'seat' AND user_id IS NULL", [$slot_id])) {
            db()->exec('ROLLBACK');
            return 'pick a free seat';
        }
        q('INSERT INTO users (name, pass_hash, agreed_at) VALUES (?, ?, CURRENT_TIMESTAMP)',
          [$name, $hash]);
        $uid = (int) db()->lastInsertId();
        if ($seats) {
            take_seat($uid, $slot_id);   // free a moment ago, and the lock is ours
        }
        if ($mac !== null) {
            q('INSERT INTO macs (mac, user_id, last_ip) VALUES (?, ?, ?)', [$mac, $uid, $addr]);
        }
        db()->exec('COMMIT');
    } catch (Throwable $e) {
        db()->exec('ROLLBACK');
        throw $e;
    }
    $user = one('SELECT * FROM users WHERE id = ?', [$uid]);
    bind_device($uid, $addr);
    signed_in($user);
    return $user;
}

/** A second device signs in with the code the first one shows: no password, no seat. */
function join_with_code(string $code): ?array
{
    $user = join_lookup($code);
    if (!$user) {
        return null;
    }
    bind_device((int) $user['id'], client_addr());
    signed_in($user);
    return $user;
}

/**
 * Drops this browser's cookie. After a side door session, the cookie it set aside comes
 * back: the browser is its owner's again. A device's own session has no sign-out in the UI.
 */
function logout(): void
{
    $token = $_COOKIE[COOKIE_DEVICE] ?? '';
    if ($token !== '') {
        q('DELETE FROM devices WHERE token_hash = ?', [hash('sha256', $token)]);
    }
    $owner = $_COOKIE[COOKIE_OWNER] ?? '';
    forget_cookie(COOKIE_OWNER);
    if ($owner !== '' && one('SELECT 1 FROM devices WHERE token_hash = ? AND side_door = 0',
                             [hash('sha256', $owner)])) {
        cookie_set(COOKIE_DEVICE, $owner, true);
    } else {
        forget_cookie(COOKIE_DEVICE);
    }
}

function bind_device(int $uid, string $addr, bool $side_door = false): void
{
    $token = bin2hex(random_bytes(32));
    q('INSERT INTO devices (user_id, token_hash, last_ip, side_door) VALUES (?, ?, ?, ?)',
      [$uid, hash('sha256', $token), $addr, $side_door ? 1 : 0]);
    cookie_set(COOKIE_DEVICE, $token, true);
}

/** Record this address against the user's slot, for the admin's seat menu. */
function learn_addr(int $uid, string $addr): void
{
    if ($addr === '') {
        return;
    }
    $slot = user_slot($uid);
    if (!$slot) {
        return;
    }
    q('INSERT INTO slot_addrs (slot_id, addr) VALUES (?, ?)
       ON CONFLICT(slot_id, addr) DO UPDATE SET last_seen = CURRENT_TIMESTAMP',
      [$slot['id'], $addr]);
}

/** First login with no slot yet: take a free one already associated with this address. */
function claim_slot(int $uid, string $addr): void
{
    if (user_slot($uid)) {
        return;
    }
    $free = one(
        "SELECT s.id FROM slots s JOIN slot_addrs a ON a.slot_id = s.id
         WHERE s.user_id IS NULL AND s.kind = 'seat' AND a.addr = ? LIMIT 1",
        [$addr]
    );
    if ($free) {
        q('UPDATE slots SET user_id = ? WHERE id = ?', [$uid, $free['id']]);
        bump_revision();
    }
}

/** Seat the admin at the server slot so the board actually shows them there. */
function pin_admin_to_server(int $uid): void
{
    $srv = one("SELECT id, user_id FROM slots WHERE kind = 'server' LIMIT 1");
    if ($srv && (int) $srv['user_id'] !== $uid) {
        q('UPDATE slots SET user_id = NULL WHERE user_id = ?', [$uid]);
        q('UPDATE slots SET user_id = ? WHERE id = ?', [$uid, $srv['id']]);
        bump_revision();
    }
}

/** The admin is always shown at the server slot, wherever they connected from. */
function user_slot(int $uid): ?array
{
    $user = one('SELECT is_admin FROM users WHERE id = ?', [$uid]);
    if ($user && (int) $user['is_admin'] === 1) {
        $srv = one("SELECT * FROM slots WHERE kind = 'server' LIMIT 1");
        if ($srv) {
            return $srv;
        }
    }
    return one('SELECT * FROM slots WHERE user_id = ? LIMIT 1', [$uid]);
}

function touch_presence(int $uid, string $addr): void
{
    q('INSERT INTO presence (user_id, last_seen, last_ip) VALUES (?, CURRENT_TIMESTAMP, ?)
       ON CONFLICT(user_id) DO UPDATE SET last_seen = CURRENT_TIMESTAMP, last_ip = ?',
      [$uid, $addr, $addr]);
}

function is_admin(?array $user): bool
{
    return $user !== null && (int) $user['is_admin'] === 1;
}

// --- CSRF: double submit. The cookie is readable by JS on purpose; an attacker on
// another origin cannot read it, which is the whole point.
function csrf_token(): string
{
    $t = $_COOKIE[COOKIE_CSRF] ?? '';
    if ($t === '' || !preg_match('/^[a-f0-9]{64}$/', $t)) {
        $t = bin2hex(random_bytes(32));
        cookie_set(COOKIE_CSRF, $t, false);
        $_COOKIE[COOKIE_CSRF] = $t;
    }
    return $t;
}

function csrf_ok(): bool
{
    $sent = $_SERVER['HTTP_X_CSRF'] ?? ($_POST['csrf'] ?? '');
    $have = $_COOKIE[COOKIE_CSRF] ?? '';
    return $have !== '' && $sent !== '' && hash_equals($have, $sent);
}
