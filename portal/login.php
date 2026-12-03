<?php
// The side door: sign in as someone in this browser only, e.g. the admin helping at a
// guest's seat (best in a private window, which forgets it by itself). The device stays
// its owner's: its MAC and address are not taken, and signing out here puts back the
// cookie the browser had before (README.md, "The side door").

require_once __DIR__ . '/lib/db.php';
require_once __DIR__ . '/lib/auth.php';

$csrf = csrf_token();
$user = current_user();
$side = $user && (int) $user['side_door'] === 1;
$owner = $user ?: device_owner();   // whose device this is, to say so

function h(?string $s): string
{
    return htmlspecialchars((string) $s, ENT_QUOTES, 'UTF-8');
}
?>
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LAN Party: sign in</title>
<link rel="stylesheet" href="assets/app.css">
</head>
<body>
<div class="welcome">
<h1>LAN Party</h1>
<?php if ($side): ?>

<form class="card" onsubmit="return signOut(event)">
    <p>Signed in as <b><?= h($user['name']) ?></b> in this browser.</p>
    <button>Sign out</button>
    <p class="hint">This browser is then whoever it was before. <a href="./">Back to the portal</a></p>
</form>

<?php else: ?>

<form class="card" onsubmit="return signIn(event)">
    <h2>Sign in as someone else</h2>
    <p class="hint">
        <?= $owner ? 'This device is <b>' . h($owner['name']) . '</b>\'s. ' : '' ?>
        Signing in here is for this browser only, until you sign out here, which brings
        back whoever this browser was signed in as. Admins helping at someone's seat: use a
        private window, which signs out by itself.
    </p>
    <input name="name" placeholder="name" autocomplete="username" required autofocus>
    <input name="pass" type="password" placeholder="password" autocomplete="current-password" required>
    <label class="check"><input type="checkbox" name="mine"> This is my device: sign it in as me from now on</label>
    <button>Sign in</button>
    <p class="err"></p>
    <p class="hint"><a href="./">Back to the portal</a></p>
</form>

<?php endif; ?>
</div>
<script>
const CSRF = <?= json_encode($csrf) ?>;
async function post(action, body) {
    const r = await fetch('api.php?do=' + action, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF': CSRF },
        body: JSON.stringify(body),
    });
    return r.json().catch(() => ({ ok: false, error: 'bad response' }));
}
async function signIn(e) {
    e.preventDefault();
    const f = e.target;
    const j = await post('login', { name: f.name.value, pass: f.pass.value, side_door: !f.mine.checked });
    if (j.ok) { location.href = './'; }
    else { f.querySelector('.err').textContent = j.error || 'sign in failed'; }
    return false;
}
async function signOut(e) {
    e.preventDefault();
    await post('logout', {});
    location.href = './';
}
</script>
</body>
</html>
