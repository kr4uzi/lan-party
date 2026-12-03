<?php
// Answers the operating systems' connectivity checks (captive.apple.com and the like,
// which dnsmasq points at this server: 230-captive-portal.md). A device someone has
// finished registering on, or every device in WAN mode "all", gets the answer that means
// "open network"; any other device is sent to the portal, which makes it show its sign-in
// window there.

require_once __DIR__ . '/lib/db.php';
require_once __DIR__ . '/lib/auth.php';
require_once __DIR__ . '/lib/captive.php';

header('Cache-Control: no-store');

if (device_through(client_addr())) {
    [$code, $type, $body] = probe_success($_SERVER['HTTP_HOST'] ?? '',
                                          parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH) ?: '/');
    http_response_code($code);
    if ($type !== '') {
        header("Content-Type: $type");
        echo $body;
    }
    exit;
}

// SetEnv in the Apache config (230-captive-portal.md); the name every client resolves
$portal = getenv('PORTAL_URL') ?: ($_SERVER['PORTAL_URL'] ?? 'http://lanparty/');
header('Location: ' . $portal, true, 302);
header('Content-Type: text/html; charset=utf-8');
echo '<!DOCTYPE html><title>LAN Party</title><a href="' . htmlspecialchars($portal) . '">Sign in to the LAN party</a>';
