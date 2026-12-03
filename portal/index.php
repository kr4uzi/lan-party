<?php
require_once __DIR__ . '/lib/db.php';
require_once __DIR__ . '/lib/auth.php';
require_once __DIR__ . '/lib/slots.php';
require_once __DIR__ . '/lib/directory.php';

$csrf = csrf_token();          // mints the cookie before anything can POST
$user = current_user();
$admin = is_admin($user);
$todo = $user ? missing_steps($user) : [];   // seat, rules: registering is not finished
$owner = $user ? null : device_owner();      // a device someone has: "welcome back", no new account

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
<title>LAN Party</title>
<link rel="stylesheet" href="assets/app.css">
</head>
<body>
<?php if (!$user || $todo): ?>

<?php
// The seat picker: the room plan with the seats on it (free ones clickable) and the same
// seats as a list, which is what the form sends.
function seat_picker(): void
{
    $seats = seat_choices();
    if (!$seats) {
        return;
    }
    $plan = (one('SELECT image_path FROM board WHERE id = 1')['image_path'] ?? '') !== '';
    $free = array_filter($seats, fn ($s) => (int) $s['free'] === 1);
    echo '<label>Your seat — where in the room you sit</label>';
    if ($plan) {
        echo '<div class="seatpick"><img src="plan.php" alt="room plan">';
        foreach ($seats as $s) {
            printf('<button type="button" class="pick%s" data-seat="%d" style="left:%s%%;top:%s%%;width:%s%%;height:%s%%"%s>%s</button>',
                   $s['free'] ? '' : ' taken', $s['id'], $s['x'] * 100, $s['y'] * 100,
                   $s['w'] * 100, $s['h'] * 100, $s['free'] ? '' : ' disabled', h($s['label']));
        }
        echo '</div>';
    }
    echo '<select name="seat" required><option value="">' . ($free ? 'pick a seat' : 'no free seat: ask the admin') . '</option>';
    foreach ($free as $s) {
        printf('<option value="%d">%s</option>', $s['id'], h($s['label'] !== '' ? $s['label'] : 'seat ' . $s['id']));
    }
    echo '</select>';
}

function rules_box(): void
{
    echo '<div class="rules">' . nl2br(h(rules_text())) . '</div>';
    echo '<label class="check"><input type="checkbox" name="agree" required> I accept the rules</label>';
}
?>

<div class="welcome">
<h1>LAN Party</h1>
<?php if ($user): ?>

<form class="card" onsubmit="return send(event, 'finish')">
    <p class="hint">Signed in as <b><?= h($user['name']) ?></b>. One more step before this
       device is on the network:</p>
    <?php if (in_array('seat', $todo, true)) { seat_picker(); } ?>
    <?php if (in_array('rules', $todo, true)) { rules_box(); } ?>
    <button>Continue</button>
    <p class="err"></p>
    <p class="hint"><a href="login.php">not you? sign in as someone else</a></p>
</form>

<?php elseif ($owner): ?>

<form class="card" id="login" onsubmit="return send(event, 'login')">
    <h2>Welcome back, <?= h($owner['name']) ?></h2>
    <p class="hint">This browser doesn't know you yet: your password, once.</p>
    <input name="name" type="hidden" value="<?= h($owner['name']) ?>" autocomplete="username">
    <input name="pass" type="password" placeholder="password" autocomplete="current-password" required autofocus>
    <button>Sign in</button>
    <p class="err"></p>
</form>

<form class="card" id="join" onsubmit="return send(event, 'join')">
    <h2>Or with the code</h2>
    <p class="hint">The one the portal shows on your other device, under the member list.</p>
    <input name="code" placeholder="XXXX-XXXX" autocomplete="one-time-code" autocapitalize="characters" spellcheck="false" maxlength="12" required>
    <button>Join</button>
    <p class="err"></p>
</form>

<form class="card" onsubmit="return send(event, 'login')">
    <h2>Not <?= h($owner['name']) ?>?</h2>
    <p class="hint">Sign in as yourself, and this device is yours. New here? Register on your own device.</p>
    <input name="name" placeholder="name" autocomplete="username" required>
    <input name="pass" type="password" placeholder="password" autocomplete="current-password" required>
    <button>Sign in</button>
    <p class="err"></p>
</form>

<?php else: ?>

<form class="card" id="register" onsubmit="return send(event, 'register')">
    <h2>New here?</h2>
    <input name="name" placeholder="your name" autocomplete="username" maxlength="40" required>
    <input name="pass" type="password" placeholder="a password (for your other devices)" autocomplete="new-password" minlength="4" required>
    <?php seat_picker(); ?>
    <?php rules_box(); ?>
    <button>Register</button>
    <p class="err"></p>
</form>

<form class="card" id="join" onsubmit="return send(event, 'join')">
    <h2>Registered on another device?</h2>
    <p class="hint">Enter the code the portal shows there, under the member list. Or sign in below.</p>
    <input name="code" placeholder="XXXX-XXXX" autocomplete="one-time-code" autocapitalize="characters" spellcheck="false" maxlength="12" required>
    <button>Join</button>
    <p class="err"></p>
</form>

<form class="card" id="login" onsubmit="return send(event, 'login')">
    <h2>Sign in</h2>
    <input name="name" placeholder="name" autocomplete="username" required>
    <input name="pass" type="password" placeholder="password" autocomplete="current-password" required>
    <button>Sign in</button>
    <p class="err"></p>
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
async function send(e, action) {
    e.preventDefault();
    const f = e.target, body = {};
    for (const el of f.elements) {
        if (el.name) body[el.name] = el.type === 'checkbox' ? el.checked : el.value;
    }
    const j = await post(action, body);
    if (j.ok) { location.reload(); }
    else { f.querySelector('.err').textContent = j.error || 'that did not work'; }
    return false;
}
// a seat on the plan picks it in the list, and the other way round
for (const form of document.forms) {
    const sel = form.elements.seat;
    if (!sel) continue;
    const mark = () => form.querySelectorAll('.pick').forEach(
        (b) => b.classList.toggle('chosen', b.dataset.seat === sel.value));
    form.querySelectorAll('.pick:not(.taken)').forEach((b) => b.addEventListener('click', () => {
        sel.value = b.dataset.seat;
        mark();
    }));
    sel.addEventListener('change', mark);
}
</script>

<?php else: ?>

<div class="grid">
    <section class="board" id="board">
        <!-- The stage shrinks to the plan image so slot percentages track the image
             itself, not the panel: the board then scales with the window. -->
        <div class="stage empty" id="stage">
            <img id="plan" alt="" hidden>
            <div class="noplan" id="noplan">
                <?= $admin ? 'No room plan yet — upload one below.' : 'No room plan yet.' ?>
            </div>
            <div id="slots"></div>
        </div>
    </section>

    <aside class="members">
        <h2>Members</h2>
        <ul id="members"></ul>
        <?php if ($admin): ?>
        <div class="admin">
            <h2>Admin</h2>
            <button onclick="addSlot()">Add slot</button>
            <form id="planform" onsubmit="return uploadPlan(event)">
                <input type="file" name="plan" accept="image/*,.svg" required>
                <button>Upload plan</button>
            </form>
            <p class="hint">Drag a slot to move it. Double-click to rename. Click to
               assign someone or see its addresses.</p>
            <?php if (directory_available()): ?>
            <details class="live" ontoggle="if (this.open) liveLoad()">
                <summary>Windows Live accounts</summary>
                <table id="livelist"></table>
                <form onsubmit="return liveCreate(event)">
                    <input name="name" placeholder="name (a-z 0-9 . _ -)" autocomplete="off" required>
                    <input name="pass" type="password" placeholder="password" autocomplete="new-password" required>
                    <label><input type="checkbox" name="admin"> admin (manages the golden image)</label>
                    <button>Add account</button>
                </form>
            </details>
            <?php endif; ?>
            <label class="hint" for="wan">Internet for</label>
            <select id="wan" onchange="setWan(this.value)">
                <?php foreach (WAN_MODES as $mode => $what): ?>
                <option value="<?= $mode ?>"<?= wan_mode() === $mode ? ' selected' : '' ?>><?= h("$mode: $what") ?></option>
                <?php endforeach; ?>
            </select>
            <button onclick="openDevices()">Devices…</button>
            <form id="rulesform" onsubmit="return saveRules(event)">
                <label class="hint" for="rules">The rules everyone accepts when they register</label>
                <textarea id="rules" name="rules" rows="4" maxlength="4000"><?= h(rules_text()) ?></textarea>
                <button>Save rules</button>
            </form>
        </div>
        <?php endif; ?>
        <?php if (!$admin): /* no code for the admin: join_lookup() */ ?>
        <div class="joincode">
            <h2>Your other devices</h2>
            <p class="hint">Open the portal on your phone and enter this code (it changes every
               10 minutes):</p>
            <p class="code" id="joincode"><?= h(join_code((int) $user['id'])) ?></p>
        </div>
        <?php endif; ?>
        <p class="me">signed in as <b><?= h($user['name']) ?></b><?= $admin ? ' (admin)' : '' ?>
        <?php if ((int) $user['side_door'] === 1): ?>
           in this browser — <a href="login.php">sign out</a></p>
        <?php else: ?>
           — <a href="login.php">sign in as someone else</a></p>
        <?php endif; ?>
    </aside>

    <section class="chat">
        <ul id="log"></ul>
        <form onsubmit="return say(event)">
            <input id="msg" placeholder="message" autocomplete="off" maxlength="1000">
            <button>Send</button>
        </form>
    </section>
</div>

<?php if ($admin): ?>
<dialog id="devices">
    <h2>Devices</h2>
    <p class="hint">Everything on the LAN now (dnsmasq's leases), and every device someone
       has. Give a device without a browser (a console, a NAS) to its owner, or to
       yourself, and let it through. "internet" is what the firewall has right now.</p>
    <p class="hint">Closing the internet (a stricter "Internet for"): tick and save the
       devices that keep it first, then change the mode. They stay online throughout.</p>
    <p class="hint err" id="devnofw" hidden>No firewall to ask (230-captive-portal.md not
       applied, or lanparty-captive-ctl not allowed): "internet" is only what the portal
       wants.</p>
    <table><thead><tr><th>device</th><th>person</th><th>name</th><th>let through</th><th>internet</th><th></th></tr></thead>
    <tbody id="devlist"></tbody></table>
    <form method="dialog"><button>Close</button></form>
</dialog>
<?php endif; ?>

<script>
const CSRF  = <?= json_encode($csrf) ?>;
const ME    = <?= json_encode($user['name']) ?>;
const ADMIN = <?= $admin ? 'true' : 'false' ?>;
</script>
<script src="assets/app.js"></script>

<?php endif; ?>
</body>
</html>
