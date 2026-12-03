<?php
// JSON endpoints. One switch, one shape: {ok: true, ...} or {ok: false, error: "..."}.

require_once __DIR__ . '/lib/db.php';
require_once __DIR__ . '/lib/auth.php';
require_once __DIR__ . '/lib/slots.php';
require_once __DIR__ . '/lib/directory.php';

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');

function out(array $data, int $code = 200): never
{
    // before the answer leaves: a phone that has just registered checks again at once
    internet_sync_if_changed();
    http_response_code($code);
    echo json_encode($data, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    exit;
}
function fail(string $msg, int $code = 400): never
{
    out(['ok' => false, 'error' => $msg], $code);
}

$do   = $_GET['do'] ?? '';
$post = $_SERVER['REQUEST_METHOD'] === 'POST';
$body = [];
if ($post) {
    $raw  = file_get_contents('php://input');
    $body = $raw !== '' ? (json_decode($raw, true) ?? []) : $_POST;
    if (!$body) {
        $body = $_POST;
    }
    // Every state change is double-submit protected. Login is exempt only in that the
    // token is minted by index.php before the form is ever shown.
    if (!csrf_ok()) {
        fail('bad csrf', 403);
    }
}

$user = current_user();

// ---------------------------------------------------------------- public-ish
if ($do === 'login') {
    if (!$post) {
        fail('POST required', 405);
    }
    // side_door: login.php, this browser only; else this device becomes theirs
    $u = login((string) ($body['name'] ?? ''), (string) ($body['pass'] ?? ''),
               !empty($body['side_door']));
    if (!$u) {
        fail('wrong name or password', 401);
    }
    out(['ok' => true, 'name' => $u['name'], 'admin' => (int) $u['is_admin'] === 1]);
}

if ($do === 'register') {
    if (!$post) {
        fail('POST required', 405);
    }
    // One person per device: this browser's, and the MAC's (register(), under the lock)
    if ($user) {
        fail("you are registered already, as {$user['name']}", 409);
    }
    if (empty($body['agree'])) {
        fail('accept the rules first');
    }
    $u = register((string) ($body['name'] ?? ''), (string) ($body['pass'] ?? ''),
                  (int) ($body['seat'] ?? 0));
    if (is_string($u)) {
        fail($u);
    }
    out(['ok' => true, 'name' => $u['name']]);
}

if ($do === 'join') {
    if (!$post) {
        fail('POST required', 405);
    }
    $u = join_with_code((string) ($body['code'] ?? ''));
    if (!$u) {
        fail('unknown or expired code: get the current one on your other device', 401);
    }
    out(['ok' => true, 'name' => $u['name']]);
}

if (!$user) {
    fail('not identified', 401);
}

if ($do === 'logout') {
    logout();
    out(['ok' => true]);
}

// Signed in, but not finished registering (an account from before, or one the admin made):
// the seat and the rules, then everything else
if ($do === 'finish') {
    if (!$post) {
        fail('POST required', 405);
    }
    $todo = missing_steps($user);
    if (in_array('rules', $todo, true) && empty($body['agree'])) {
        fail('accept the rules first');
    }
    if (in_array('seat', $todo, true) && !take_seat((int) $user['id'], (int) ($body['seat'] ?? 0))) {
        fail('pick a free seat');
    }
    if (in_array('rules', $todo, true)) {
        agree((int) $user['id']);
    }
    if ((int) $user['side_door'] === 0) {
        // finishing here is an explicit sign-in on this device: it goes through. (A cookie
        // from before the captive portal has no MAC recorded for it yet.)
        signed_in($user);
    }
    out(['ok' => true]);
}
if (missing_steps($user)) {
    fail('finish registering first (seat, rules)', 403);
}

if ($do === 'joincode') {
    if (is_admin($user)) {
        fail('admins sign in with their password: no join code', 403);   // join_lookup()
    }
    out(['ok' => true, 'code' => join_code((int) $user['id'])]);
}

if ($do === 'state') {
    out(['ok' => true] + board_state(is_admin($user)) + ['members' => members()]);
}

if ($do === 'say') {
    $text = trim((string) ($body['body'] ?? ''));
    if ($text === '') {
        fail('empty');
    }
    q('INSERT INTO messages (user_id, body) VALUES (?, ?)',
      [(int) $user['id'], mb_substr($text, 0, 1000)]);
    out(['ok' => true]);
}

// -------------------------------------------------------------------- admin
// Checked here on the server. Hiding the controls in the UI is not a permission model.
if (!is_admin($user)) {
    fail('admin only', 403);
}

// Windows Live accounts (lib/directory.php), separate from the portal's users. The helper
// behind the socket checks every field itself; this only passes the known ones on.
if (str_starts_with($do, 'live.')) {
    $action = substr($do, 5);
    if (!in_array($action, ['list', 'create', 'edit', 'delete'], true)) {
        fail('unknown action: ' . $do, 404);
    }
    if (!directory_available()) {
        fail('Windows Live accounts are not set up on this server', 404);
    }
    $request = ['do' => $action];
    foreach (['name', 'password', 'user', 'admin'] as $key) {
        if (array_key_exists($key, $body)) {
            $request[$key] = $body[$key];
        }
    }
    $answer = directory_call($request);
    if (empty($answer['ok'])) {
        fail((string) ($answer['error'] ?? 'refused'));
    }
    out($answer);
}

switch ($do) {
    case 'slot.create':
        out(['ok' => true, 'id' => slot_create(trim((string) ($body['label'] ?? 'Seat')))]);

    case 'slot.move':
        slot_move((int) ($body['id'] ?? 0), (float) ($body['x'] ?? 0), (float) ($body['y'] ?? 0),
                  (float) ($body['w'] ?? 0.08), (float) ($body['h'] ?? 0.06));
        out(['ok' => true]);

    case 'slot.label':
        slot_label((int) ($body['id'] ?? 0), trim((string) ($body['label'] ?? '')));
        out(['ok' => true]);

    case 'slot.assign':
        slot_assign((int) ($body['id'] ?? 0), (int) ($body['user_id'] ?? 0));
        out(['ok' => true]);

    case 'slot.delete':
        slot_delete((int) ($body['id'] ?? 0));
        out(['ok' => true]);

    case 'slot.addr.add':
        slot_addr_add((int) ($body['id'] ?? 0), (string) ($body['addr'] ?? ''));
        out(['ok' => true]);

    case 'slot.addr.del':
        slot_addr_del((int) ($body['id'] ?? 0), (string) ($body['addr'] ?? ''));
        out(['ok' => true]);

    case 'board.upload':
        if (empty($_FILES['plan']['tmp_name'])) {
            fail('no file');
        }
        $info = @getimagesize($_FILES['plan']['tmp_name']);
        // Trust the bytes, not the filename or the browser's content type.
        $ext = match ($info[2] ?? 0) {
            IMAGETYPE_PNG  => 'png',
            IMAGETYPE_JPEG => 'jpg',
            IMAGETYPE_GIF  => 'gif',
            IMAGETYPE_WEBP => 'webp',
            default        => null,
        };
        if ($ext === null) {
            // SVG has no getimagesize signature; accept it only if it parses as XML.
            $head = (string) file_get_contents($_FILES['plan']['tmp_name'], false, null, 0, 512);
            if (stripos($head, '<svg') !== false) {
                $ext  = 'svg';
                $info = [0, 0];
            } else {
                fail('not an image (png, jpg, gif, webp or svg)');
            }
        }
        $name = 'plan.' . $ext;
        foreach (glob(PORTAL_DATA . '/plan.*') ?: [] as $old) {
            @unlink($old);
        }
        if (!move_uploaded_file($_FILES['plan']['tmp_name'], PORTAL_DATA . '/' . $name)) {
            fail('could not store the upload', 500);
        }
        q('UPDATE board SET image_path = ?, image_w = ?, image_h = ?,
                            updated_at = CURRENT_TIMESTAMP WHERE id = 1',
          [$name, (int) ($info[0] ?? 0), (int) ($info[1] ?? 0)]);
        bump_revision();
        out(['ok' => true, 'path' => $name]);

    case 'user.create':
        $n = trim((string) ($body['name'] ?? ''));
        $p = (string) ($body['pass'] ?? '');
        if ($n === '' || strlen($p) < 4) {
            fail('name required, password at least 4 characters');
        }
        if (one('SELECT id FROM users WHERE name = ?', [$n])) {
            fail('that name is taken');
        }
        q('INSERT INTO users (name, pass_hash, is_admin) VALUES (?, ?, 0)',
          [$n, password_hash($p, PASSWORD_DEFAULT)]);
        out(['ok' => true, 'id' => (int) db()->lastInsertId()]);

    case 'devices':
        out(['ok' => true, 'wan' => wan_mode(), 'devices' => devices_list(),
             'firewall' => internet_firewall() !== null,   // false: "internet" is only the plan
             'users' => all('SELECT id, name FROM users ORDER BY name COLLATE NOCASE')]);

    case 'device.set':
        if (!device_set((string) ($body['mac'] ?? ''), (int) ($body['user_id'] ?? 0),
                        (string) ($body['label'] ?? ''), !empty($body['unlocked']))) {
            fail('needs a MAC (aa:bb:cc:dd:ee:ff) and a person');
        }
        out(['ok' => true]);

    case 'device.remove':
        device_remove((string) ($body['mac'] ?? ''));
        out(['ok' => true]);

    case 'wan.set':
        if (!wan_set((string) ($body['mode'] ?? ''))) {
            fail('unknown mode');
        }
        out(['ok' => true]);

    case 'rules.set':
        $text = trim((string) ($body['rules'] ?? ''));
        if ($text === '') {
            fail('the rules cannot be empty');
        }
        rules_set(mb_substr($text, 0, 4000));
        out(['ok' => true]);
}

fail('unknown action: ' . $do, 404);
