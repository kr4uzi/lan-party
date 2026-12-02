#!/usr/bin/env python3
"""Tests for configure.py: python3 -m unittest test_configure (from the repo root).

The hardware is a fake /sys/class/net tree plus recorded command output (iw, ip,
udevadm), so this runs anywhere, without wifi cards or root."""
import contextlib
import io
import json
import re
import os
import stat
import tempfile
import unittest
from pathlib import Path

import apply
import configure as c

PHY_AP = """Wiphy phy1
	wiphy index: 1
	max # scan SSIDs: 20
	Supported interface modes:
		 * IBSS
		 * managed
		 * AP
		 * AP/VLAN
		 * monitor
	Band 1:
		Capabilities: 0x1ff
		Frequencies:
			* 2412.0 MHz [1] (20.0 dBm)
			* 2437.0 MHz [6] (20.0 dBm)
			* 2442.0 MHz [7] (20.0 dBm)
			* 2462.0 MHz [11] (20.0 dBm)
			* 2467.0 MHz [12] (20.0 dBm) (no IR)
			* 2484.0 MHz [14] (disabled)
	Band 2:
		Frequencies:
			* 5180.0 MHz [36] (23.0 dBm)
			* 5200.0 MHz [40] (23.0 dBm)
			* 5260.0 MHz [52] (20.0 dBm) (no IR, radar detection)
			* 5745.0 MHz [149] (disabled)
	Band 4:
		Frequencies:
			* 5955.0 MHz [1] (no IR)
	Supported commands:
		 * new_interface
	valid interface combinations:
		 * #{ managed } <= 1, #{ AP, P2P-client, P2P-GO } <= 1,
		   total <= 2, #channels <= 1
		 * #{ managed } <= 2, #{ P2P-device } <= 1,
		   total <= 3, #channels <= 2
"""

PHY_NO_AP = """Wiphy phy0
	Supported interface modes:
		 * IBSS
		 * managed
		 * AP/VLAN
		 * monitor
	Band 1:
		Frequencies:
			* 2412 MHz [1] (20.0 dBm)
"""

SCAN = """BSS 00:11:22:33:44:55(on wlan0) -- associated
	freq: 5180.0
	capability: ESS Privacy ShortSlotTime (0x0411)
	signal: -48.00 dBm
	SSID: venue-wifi
	RSN:	 * Version: 1
		 * Group cipher: CCMP
		 * Authentication suites: PSK SAE
BSS 00:11:22:33:44:66(on wlan0)
	freq: 2437
	capability: ESS Privacy (0x0011)
	signal: -60.00 dBm
	SSID: office
	RSN:	 * Version: 1
		 * Authentication suites: IEEE 802.1X
BSS 00:11:22:33:44:77(on wlan0)
	freq: 2412
	capability: ESS (0x0001)
	signal: -70.00 dBm
	SSID: caf\\xc3\\xa9 guest
BSS 00:11:22:33:44:88(on wlan0)
	freq: 2437
	capability: ESS Privacy (0x0011)
	signal: -55.00 dBm
	SSID:
	RSN:	 * Authentication suites: SAE
BSS 00:11:22:33:44:99(on wlan0)
	freq: 2462
	capability: ESS Privacy (0x0011)
	signal: -80.00 dBm
	SSID: oldrouter
"""


def make_sysfs(root):
    """enp0s5/enp1s0/enp2s0 virtio (no speed), wlan0 (no AP), wlan1 (AP), lo, a bond."""
    net = Path(root, "net")
    drivers = Path(root, "drivers")
    cards = {"enp0s5": ("00:1c:42:00:00:05", "virtio_net", None, "1"),
             "enp1s0": ("00:1c:42:00:00:10", "virtio_net", None, "1"),
             "enp2s0": ("00:1c:42:00:00:20", "virtio_net", None, "0"),
             "wlan0": ("aa:bb:cc:00:00:01", "iwlwifi", "phy0", None),
             "wlan1": ("aa:bb:cc:00:00:02", "mt7921u", "phy1", None)}
    for name, (mac, driver, phy, carrier) in cards.items():
        d = net / name
        (d / "device").mkdir(parents=True)
        (drivers / driver).mkdir(parents=True, exist_ok=True)
        os.symlink(drivers / driver, d / "device" / "driver")
        (d / "address").write_text(mac + "\n")
        (d / "speed").write_text("-1\n")
        if carrier:
            (d / "carrier").write_text(carrier + "\n")
        if phy:
            (d / "phy80211").mkdir()
            (d / "phy80211" / "name").write_text(phy + "\n")
            (d / "wireless").mkdir()
    for name in ("lo", "partybond"):
        (net / name).mkdir(parents=True)
        (net / name / "address").write_text("00:00:00:00:00:00\n")
    return net


def fake_run(args, timeout=60):
    if args[:2] == ["ip", "-j"]:
        # enp1s0 is a bond member: its address is the bond's, permaddr its own
        return json.dumps([{"ifname": "enp1s0", "address": "00:1c:42:00:00:05",
                            "permaddr": "00:1c:42:00:00:10"}, {"ifname": "lo"}])
    if args[0] == "udevadm":
        return "ID_MODEL_FROM_DATABASE=Virtio network device\n"
    if args[:2] == ["iw", "phy"]:
        return {"phy0": PHY_NO_AP, "phy1": PHY_AP}[args[2]]
    if args[:2] == ["iw", "dev"]:
        return SCAN
    return ""


class Docs(unittest.TestCase):
    def test_features(self):
        f = c.scan_features()
        self.assertEqual(f["win11"].needs, ["windows"])
        self.assertEqual(f["liveboot"].docs, ["435", "440", "441", "442"])
        self.assertIn("wifi-ap", f)
        self.assertTrue(all(name.islower() for name in f), list(f))

    def test_needs(self):
        f = c.scan_features()
        self.assertEqual(c.with_needs(["win11", "bf2"], f), ["windows", "win11", "bf2"])

    def test_env_reference(self):
        ref = {v.name: v for v in c.scan_env_reference()}
        self.assertTrue(ref["PORTAL_URL"].optional)
        self.assertEqual(ref["PORTAL_URL"].doc, "420-pxe-thinclient.md")
        self.assertEqual(ref["PORTAL_URL"].example, "http://lanparty/")
        self.assertFalse(ref["LAN_MACS"].optional)
        self.assertIn("partylan0", ref["LAN_MACS"].help)
        self.assertEqual(ref["BOND_MODE"].example, "balance-tlb")


class EnvFile(unittest.TestCase):
    def test_roundtrip(self):
        env = {"LAN_MACS": "00:1c:42:00:00:10 00:1c:42:00:00:20", "WAN_MACS": "",
               "AP_PASSPHRASE": "it's a \"#secret\" $HOME", "FEATURES": "windows win11",
               "CUSTOM": "kept"}
        text = c.render_env(env, c.scan_env_reference())
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "env")
            c.write_private(p, text)
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
            back = apply.read_env(p)
            c.write_private(p, text)
            self.assertTrue(Path(d, "env.prev").is_file())
        self.assertEqual(back, {k: v for k, v in env.items() if v})
        self.assertNotIn("WAN_MACS", text)


class Wpa(unittest.TestCase):
    def test_psk_vector(self):
        # IEEE 802.11i, H.4.1: passphrase "password", SSID "IEEE"
        self.assertEqual(c.wpa_psk("IEEE", "password"),
                         "f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e")

    def test_edit_keeps_the_rest(self):
        w = c.WpaConf('ctrl_interface=/run/wpa_supplicant\ncountry=DE\nupdate_config=1\n\n'
                      'network={\n    ssid="old"\n    psk="plain"\n    priority=10\n}\n'
                      'network={\n    ssid="corp"\n    key_mgmt=WPA-EAP\n}\n')
        w.add("venue", "psk", "venuepassword")
        w.add("wpa3", "sae", "x")
        w.add("hidden net", "open", hidden=True)
        w.remove("old")
        out = w.render("CH")
        self.assertIn("country=CH", out)
        self.assertNotIn("country=DE", out)
        self.assertIn("key_mgmt=WPA-EAP", out)
        self.assertNotIn("venuepassword", out)
        self.assertIn(f"psk={c.wpa_psk('venue', 'venuepassword')}", out)
        self.assertIn('sae_password="x"', out)
        self.assertEqual(c.WpaConf(out).networks(), [("corp", 0), ("venue", 11), ("wpa3", 12), ("hidden net", 13)])


class Radio(unittest.TestCase):
    def test_phy(self):
        r = c.parse_phy("phy1", PHY_AP)
        self.assertTrue(r.ap)
        self.assertEqual(r.max_channels, 2)
        self.assertEqual(sorted(ch.number for ch in r.ap_channels()), [1, 6, 7, 11, 36, 40])
        self.assertEqual(r.bands(), ["2.4", "5", "6"])  # 6 GHz channel 1 leaves 2.4 GHz channel 1 alone
        self.assertFalse(c.parse_phy("phy0", PHY_NO_AP).ap)

    def test_scan(self):
        nets = {b.bssid[-2:]: b for b in c.parse_scan(SCAN)}
        self.assertEqual((nets["55"].ssid, nets["55"].security, nets["55"].channel), ("venue-wifi", "psk", 36))
        self.assertEqual(nets["66"].security, "eap")
        self.assertEqual((nets["77"].ssid, nets["77"].security), ("café guest", "open"))
        self.assertEqual((nets["88"].ssid, nets["88"].security), ("", "sae"))
        self.assertEqual(nets["99"].security, "wep")
        # what the list shows
        self.assertEqual([nets[k].kind for k in ("55", "66", "77", "88", "99")],
                         ["WPA2/WPA3", "Enterprise", "open", "WPA3", "WEP"])
        self.assertEqual((nets["55"].strength, nets["55"].bars, nets["55"].band), (100, "▂▄▆█", "5 GHz"))
        self.assertEqual((nets["99"].strength, nets["99"].bars, nets["99"].band), (40, "▂▄  ", "2.4 GHz"))

    def test_rank_prefers_quiet_5ghz(self):
        rows = c.rank_channels(c.parse_phy("phy1", PHY_AP), c.parse_scan(SCAN))
        self.assertEqual((rows[0]["channel"], rows[0]["hw_mode"]), (40, "a"))  # 36 has the venue on it
        self.assertTrue(rows[0].get("recommended"))

    def test_rank_24ghz_only(self):
        no5 = PHY_AP.replace("(23.0 dBm)", "(23.0 dBm) (no IR)")
        rows = c.rank_channels(c.parse_phy("phy1", no5), c.parse_scan(SCAN))
        self.assertEqual((rows[0]["channel"], rows[0]["hw_mode"]), (11, "g"))  # 1 and 6 are busier
        self.assertNotIn(36, [r["channel"] for r in rows])

    def test_passphrase(self):
        p = c.passphrase()
        self.assertTrue(8 <= len(p) <= 63 and p.isascii(), p)


class Hardware(unittest.TestCase):
    def test_nics(self):
        with tempfile.TemporaryDirectory() as d:
            nics = {n.name: n for n in c.Hardware(make_sysfs(d), fake_run).nics()}
        self.assertEqual(sorted(nics), ["enp0s5", "enp1s0", "enp2s0", "wlan0", "wlan1"])
        self.assertEqual(nics["enp1s0"].mac, "00:1c:42:00:00:10")  # permaddr, not the bond's
        self.assertEqual((nics["enp0s5"].speed, nics["enp0s5"].link, nics["enp0s5"].driver), (0, True, "virtio_net"))
        self.assertEqual((nics["wlan1"].wireless, nics["wlan1"].phy), (True, "phy1"))
        self.assertEqual(nics["enp0s5"].model, "Virtio network device")


class WizardRun(unittest.TestCase):
    ANSWERS = {
        # each card's dialog, then Back (the default)
        "network": ["card:00:1c:42:00:00:10", "card:00:1c:42:00:00:20", "card:00:1c:42:00:00:05",
                    "card:aa:bb:cc:00:00:01", "card:aa:bb:cc:00:00:02"],
        "card.enp1s0": "lan",
        "card.enp2s0": "lan",
        "card.enp0s5": "wan",
        "card.wlan0": "uplink",
        "wifi.country": "ch",
        "card.wlan1": "ap",
        "wifi": ["nets", "pass", "chan"],
        "wifi.nets": ["scan"],
        "wifi.scan": "0",
        "wifi.password": "venuepassword",
        "wifi.pass.how": "generate",
        "features": ["win11", "thinclient"],
        "values": ["PUBLIC_NAME"],
        "values.PUBLIC_NAME": "lan.example.org",
    }

    def setUp(self):
        self.out = io.StringIO()
        quiet = contextlib.redirect_stdout(self.out)
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def wizard(self, d, answers):
        out = Path(d, "env")
        return c.Wizard(c.Scripted(json.loads(json.dumps(answers))), c.Hardware(Path(d, "net"), fake_run),
                        out, out, Path(d, "wpa.conf"), root=True)

    def test_first_run_then_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            w = self.wizard(d, self.ANSWERS)
            self.assertEqual(w.run(), 0)
            env = apply.read_env(Path(d, "env"))
            self.assertEqual(env["LAN_MACS"], "00:1c:42:00:00:10 00:1c:42:00:00:20")
            self.assertEqual(env["WAN_MACS"], "00:1c:42:00:00:05")
            self.assertEqual(env["LAN_SPEED"], "1G")  # virtio: no speed
            self.assertEqual(env["BOND_MODE"], "balance-tlb")
            self.assertEqual((env["WIFI_MAC"], env["AP_MAC"]), ("aa:bb:cc:00:00:01", "aa:bb:cc:00:00:02"))
            self.assertEqual(env["WIFI_COUNTRY"], "CH")
            self.assertEqual((env["AP_CHANNEL"], env["AP_HW_MODE"], env["AP_SSID"]), ("40", "a", "lanparty"))
            self.assertGreaterEqual(len(env["AP_PASSPHRASE"]), 8)
            self.assertEqual(env["FEATURES"].split(), ["wifi-uplink", "wifi-ap", "thinclient", "windows", "win11"])
            self.assertEqual(env["PUBLIC_NAME"], "lan.example.org")
            self.assertNotIn("PORTAL_URL", env)  # optional and left empty: build.sh's default
            wpa = Path(d, "wpa.conf").read_text()
            self.assertIn("country=CH", wpa)
            self.assertIn(f"psk={c.wpa_psk('venue-wifi', 'venuepassword')}", wpa)
            self.assertNotIn("venuepassword", wpa)
            self.assertEqual(stat.S_IMODE(Path(d, "wpa.conf").stat().st_mode), 0o600)
            # the docs see it the way apply.py will
            self.assertTrue(apply.holds(apply.parse_doc(c.HERE / "434-pxe-windows-11.md").requires, env))
            self.assertTrue(apply.holds(apply.parse_doc(c.HERE / "210-tls.md").requires, env))

            # again, every question at its default: nothing changes
            before = Path(d, "env").read_text()
            w2 = self.wizard(d, {})
            self.assertEqual(w2.run(), 0)
            self.assertEqual(w2.changes(), [])
            self.assertEqual(Path(d, "env").read_text(), before)
            self.assertEqual(w2.changed_docs(w2.applying_docs(w2.env)), [])

    def test_next_docs_are_only_what_changed(self):
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            # an older env file without BOND_MODE: its default filled in is no change
            Path(d, "env").write_text('WAN_MACS=00:1c:42:00:00:05\nLAN_MACS="00:1c:42:00:00:10 00:1c:42:00:00:20"\n'
                                      'LAN_SPEED=1G\nFEATURES="thinclient"\n')
            w = self.wizard(d, {"features": ["thinclient", "memtest86plus"]})
            self.assertEqual(w.run(), 0)
            self.assertEqual(w.changes(), ["  FEATURES: thinclient -> memtest86plus thinclient"])
            # the feature's doc only; FEATURES is no value of 420 (it follows 420 in the reference)
            self.assertEqual(w.changed_docs(w.applying_docs(w.env)), ["000-server.md", "410-pxe-tools.md"])

    def test_esc_returns_to_the_menu(self):
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            # Esc in a card's and the bond mode dialog: back in the network list, nothing changed
            lan = "card:00:1c:42:00:00:10"
            w = self.wizard(d, dict(self.ANSWERS, **{"network": [lan, "mode", lan],
                                                     "card.enp1s0": ["<", "lan"], "network.mode": "<"}))
            self.assertEqual(w.run(), 0)
            asked = re.findall(r"^\[([\w.]+)\]", self.out.getvalue(), re.M)
            self.assertEqual(asked[:7], ["main", "network", "card.enp1s0", "network", "network.mode", "network",
                                         "card.enp1s0"])
            self.assertEqual(apply.read_env(Path(d, "env"))["LAN_MACS"], "00:1c:42:00:00:10")

    def test_quit(self):
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            # nothing changed: Quit on the main screen quits
            with self.assertRaises(KeyboardInterrupt):  # main(): "Cancelled: nothing written."
                self.wizard(d, {"main": "<"}).run()
            # changes: it asks first; No stays, Yes quits
            w = self.wizard(d, {"main": ["features", "<", "<"], "features": ["bf2"], "quit": [False, True]})
            with self.assertRaises(KeyboardInterrupt):
                w.run()
            self.assertEqual(w.ui.asked["quit"], 2)
            self.assertFalse(Path(d, "env").exists())

    def test_back_on_the_summary(self):
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            # Back on the summary, change a feature, then write
            w = self.wizard(d, dict(self.ANSWERS, main=["network", "review", "features", "review"],
                                    features=["thinclient", "bf2"], write=[False, True]))
            self.assertEqual(w.run(), 0)
            features = apply.read_env(Path(d, "env"))["FEATURES"].split()
            self.assertEqual([f for f in features if f not in c.WIFI_FEATURES], ["thinclient", "bf2"])

    def test_check_before_the_summary(self):
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            # no LAN port yet: the summary does not open, the cursor goes to the network
            w = self.wizard(d, {"main": ["review", "network", "review"], "network": ["card:00:1c:42:00:00:10"],
                                "card.enp1s0": "lan"})
            self.assertEqual(w.run(), 0)
            asked = re.findall(r"^\[([\w.]+)\]", self.out.getvalue(), re.M)
            self.assertEqual(asked[:2], ["main", "main"])  # no summary in between
            self.assertIn("Give at least one card the role LAN", self.out.getvalue())

    def test_stop_waiting_for_a_cable(self):
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            w = self.wizard(d, dict(self.ANSWERS, network=["card:00:1c:42:00:00:10", "plug"]))
            w.ui.countdown = lambda *a: (_ for _ in ()).throw(c.Back())  # Stop pressed
            ups = []
            w.hw.carriers = lambda names: dict.fromkeys(names)  # all down: raised for watching
            w.hw.set_up = lambda name, up=True: ups.append((name, up))
            self.assertEqual(w.run(), 0)  # back in the wired menu, and on from there
            self.assertNotIn("No port changed", self.out.getvalue())
            raised = {n for n, up in ups if up}
            self.assertTrue(raised)
            self.assertEqual({n for n, up in ups if not up}, raised)  # and down again

    def test_country_from_the_list(self):
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            base = dict(self.ANSWERS, network=["card:00:1c:42:00:00:10", "card:aa:bb:cc:00:00:01"],
                        wifi=["country"], **{"card.wlan0": "uplink", "wifi.check.nets": True})
            Path(d, "wpa.conf").write_text('country=CH\nctrl_interface=/run/wpa_supplicant\n\n'
                                           'network={\n\tssid="venue"\n\tkey_mgmt=NONE\n}\n')
            cases = [({"wifi.country": "Germany"}, "DE"),  # by name, as whiptail returns it
                     ({"wifi.country": "Other...", "wifi.country.code": "at"}, "AT")]
            for answers, want in cases:
                w = self.wizard(d, dict(base, **answers))
                self.assertEqual(w.run(), 0)
                self.assertEqual(apply.read_env(Path(d, "env"))["WIFI_COUNTRY"], want)
                # the uplink's file follows the country, its networks unchanged
                wpa = Path(d, "wpa.conf").read_text()
                self.assertIn(f"country={want}\n", wpa)
                self.assertNotIn("country=CH", wpa)
                self.assertIn('ssid="venue"', wpa)
            # without tzdata's list: the code is typed in
            orig = c.countries
            c.countries = lambda: {}
            try:
                w = self.wizard(d, dict(base, network=["card:aa:bb:cc:00:00:01"], wifi=["country"],
                                        **{"card.wlan0": "uplink", "wifi.country.code": "fr"}))
                self.assertEqual(w.run(), 0)
            finally:
                c.countries = orig
            self.assertEqual(apply.read_env(Path(d, "env"))["WIFI_COUNTRY"], "FR")

    def test_settings_name_their_feature(self):
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            w = self.wizard(d, dict(self.ANSWERS, main=["features", "values"], values=["ROOT_PW"],
                                    features=["thinclient"], **{"values.ROOT_PW": "pw"}))
            self.assertEqual(w.run(), 0)
            groups = {v.name: w.value_group(v) for v in w.value_vars()}
            self.assertEqual((groups["ROOT_PW"], groups["PUBLIC_NAME"]), ("thinclient", "tls"))

    def test_liveboot_settings_only_with_liveboot(self):
        live = {"WIN_LIVEBOOT_DISK", "WIN_LIVEBOOT_DISK_SIZE", "WIN_LIVEBOOT_AD_DOMAIN",
                "WIN_LIVEBOOT_AD_ADMIN_PASSWORD", "WIN_LIVEBOOT_HTTPS_ONLY"}
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            w = self.wizard(d, self.ANSWERS)
            w.env["FEATURES"] = "windows win11"
            self.assertFalse(live & {v.name for v in w.value_vars()})
            w.env["FEATURES"] = "windows win11 liveboot"
            groups = {v.name: w.value_group(v) for v in w.value_vars()}
            self.assertEqual({n: groups.get(n) for n in live}, dict.fromkeys(live, "liveboot"))
        self.assertTrue(c.secret("WIN_LIVEBOOT_AD_ADMIN_PASSWORD"))
        self.assertFalse(c.secret("WIN_LIVEBOOT_AD_DOMAIN"))

    def test_no_lan_port_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            with self.assertRaises(SystemExit):  # the summary never opens: the main screen keeps coming back
                self.wizard(d, {}).run()

    def test_several_uplinks_and_the_lan_order(self):
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            # LAN in the list's order whatever the order of picking; uplinks in the order given,
            # until one is made the first choice
            w = self.wizard(d, dict(self.ANSWERS, network=["card:00:1c:42:00:00:20", "card:00:1c:42:00:00:10",
                                                           "card:00:1c:42:00:00:05", "card:aa:bb:cc:00:00:01",
                                                           "card:aa:bb:cc:00:00:01"],
                                    **{"card.enp2s0": "lan", "card.enp1s0": "lan", "card.enp0s5": "wan",
                                       "card.wlan0": ["uplink", "none"]}))
            self.assertEqual(w.run(), 0)
            env = apply.read_env(Path(d, "env"))
            self.assertEqual(env["LAN_MACS"], "00:1c:42:00:00:10 00:1c:42:00:00:20")
            self.assertEqual(env["WAN_MACS"], "00:1c:42:00:00:05")
            self.assertNotIn("WIFI_MAC", env)
            self.assertNotIn("wifi-uplink", env["FEATURES"])
            # wlan0 can only be a wifi uplink; enp2s0 moves from the LAN to the uplinks, then first
            w = self.wizard(d, {"network": ["card:00:1c:42:00:00:20", "card:00:1c:42:00:00:20"],
                                "card.enp2s0": ["wan", "first"]})
            self.assertEqual(w.run(), 0)
            env = apply.read_env(Path(d, "env"))
            self.assertEqual(env["LAN_MACS"], "00:1c:42:00:00:10")
            self.assertEqual(env["WAN_MACS"], "00:1c:42:00:00:20 00:1c:42:00:00:05")
            self.assertIn("Uplink 2", w.card_row(w.by_mac("00:1c:42:00:00:05")))

    def test_wan_mac_becomes_wan_macs(self):
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            Path(d, "env").write_text('WAN_MAC=00:1c:42:00:00:05\nLAN_MACS="00:1c:42:00:00:10"\nLAN_SPEED=1G\n')
            w = self.wizard(d, {})
            self.assertEqual(w.run(), 0)
            env = apply.read_env(Path(d, "env"))
            self.assertEqual(env["WAN_MACS"], "00:1c:42:00:00:05")
            self.assertNotIn("WAN_MAC", env)
            self.assertIn("100-network.md", w.changed_docs(w.applying_docs(w.env)))  # partywan -> partywan0
            # the firewall first, which then knows partywan0: 100 stops at its reboot
            self.assertIn("sudo ./apply.py 120-firewall.md 000-server.md 100-network.md", self.out.getvalue())

    def test_ap_card_without_ap_mode(self):
        with tempfile.TemporaryDirectory() as d:
            make_sysfs(d)
            answers = dict(self.ANSWERS, **{"network": ["card:00:1c:42:00:00:10", "card:aa:bb:cc:00:00:01"],
                                            "card.wlan0": "ap"})
            self.assertEqual(self.wizard(d, answers).run(), 0)
            env = apply.read_env(Path(d, "env"))
            self.assertNotIn("AP_MAC", env)
            self.assertNotIn("wifi-ap", env["FEATURES"])


if __name__ == "__main__":
    unittest.main()
