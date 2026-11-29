#!/usr/bin/env python3
"""Write the server description (/etc/lanparty/env) with dialogs, like the Ubuntu installer.

  sudo ./configure.py             the dialogs (whiptail; plain prompts without it)
  ./configure.py --features       the optional parts the docs declare
  ./configure.py --plain          plain prompts instead of whiptail
  ./configure.py --output FILE    write FILE instead of the env file (no root needed;
                                  wifi scans and the port LED still need root)
  ./configure.py --answers FILE   answers from a JSON file instead of a person (tests,
                                  VMs); every question it does not answer gets its default

It reads the current file first, so running it again changes it. It applies nothing:
sudo ./apply.py does (the summary also names just the docs that changed). Besides the env file it writes
only the venue networks of the wifi uplink (wpa_supplicant-partywifi.conf).

  LANPARTY_ENV    the env file (default /etc/lanparty/env)
"""
import argparse
import contextlib
import getpass
import hashlib
import json
import math
import os
import re
import secrets
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import termios
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import apply  # noqa: E402  the docs' parser and conditions, shared with the runner

WPA_CONF = "/etc/wpa_supplicant/wpa_supplicant-partywifi.conf"
BACKTITLE = "LAN party server setup"
# 100-network.md names a tethered phone by its driver: never a LAN port or the wired uplink
TETHER_DRIVERS = {"rndis_host", "cdc_ncm", "ipheth"}
# NICs that report no link speed, which balance-tlb and 802.3ad need (LAN_SPEED)
VIRTUAL_DRIVERS = {"virtio_net", "prl_eth", "hv_netvsc", "xen-netfront"}
BOND_MODES = [
    ("balance-tlb", "any switch, also unmanaged: outbound spread by load (default)"),
    ("802.3ad", "managed switch with LACP on these ports: both directions"),
    ("active-backup", "any switch: one port at a time, the others stand by"),
]
# set by their own screens, not by the generic list of values
DEFAULTS = {"BOND_MODE": "balance-tlb"}  # what the docs do when the value is empty
HANDLED = {"WAN_MACS", "WAN_MAC", "LAN_MACS", "LAN_SPEED", "BOND_MODE", "WIFI_MAC", "AP_MAC", "WIFI_COUNTRY",
           "AP_SSID", "AP_CHANNEL", "AP_HW_MODE", "AP_PASSPHRASE", "FEATURES"}
WIFI_FEATURES = {"wifi-uplink", "wifi-ap"}


def secret(name):
    return bool(re.search(r"PASS|(^|_)PW($|_)|SECRET|TOKEN", name))


# --------------------------------------------------------------------------- the docs

FEATURE_RE = re.compile(r"<!--\s*feature\s+([\w.-]+)((?:\s+needs(?:\s+[\w.-]+)+)?)\s*:\s*(.*?)\s*-->")


@dataclass
class Feature:
    name: str
    desc: str = ""
    needs: list = field(default_factory=list)
    docs: list = field(default_factory=list)  # numbers of the docs that use it


def scan_features(docs_dir=HERE):
    """Every feature a doc declares (<!-- feature ... -->) or uses (requires/if=)."""
    feats, titles = {}, {}
    for path in sorted(docs_dir.glob("[0-9][0-9][0-9]-*.md")):
        text = path.read_text()
        number = path.name[:3]
        for m in FEATURE_RE.finditer(text):
            f = feats.setdefault(m[1], Feature(m[1]))
            f.desc = m[3]
            f.needs = [w for w in m[2].split() if w != "needs"]
        doc = apply.parse_doc(path)
        conds = " ".join([doc.requires] + [b.cond for b in doc.blocks])
        for name in re.findall(r"feature:([\w.-]+)", conds):
            f = feats.setdefault(name, Feature(name))
            if number not in f.docs:
                f.docs.append(number)
            title = next((ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")), path.stem)
            titles.setdefault(name, title)
    for name, f in feats.items():
        f.desc = f.desc or titles.get(name, name)
    return dict(sorted(feats.items(), key=lambda kv: (kv[1].docs or ["999"])[0]))


def with_needs(chosen, feats):
    """The chosen features plus everything they need, in a stable order."""
    out, todo = [], list(chosen)
    while todo:
        name = todo.pop(0)
        if name in out:
            continue
        out.append(name)
        todo += feats[name].needs if name in feats else []
    order = list(feats)
    return sorted(out, key=lambda n: order.index(n) if n in order else len(order))


@dataclass
class Var:
    name: str
    example: str
    help: str
    doc: str        # the doc it belongs to, e.g. 210-tls.md
    optional: bool  # "#NAME=" in the reference: left out unless set


def scan_env_reference(path=HERE / "000-server.md"):
    """The ```sh env block of 000-server.md: names, examples, help, and their doc."""
    m = re.search(r"^```\w*[ \t]+env[ \t]*\n(.*?)^```", path.read_text(), re.M | re.S)
    out, doc = [], ""
    for line in (m[1] if m else "").splitlines():
        if not line.strip():
            doc = ""  # a blank line ends a doc's group
            continue
        d = re.match(r"#\s*(\d{3}-[\w.-]+\.md)", line)
        if d:
            doc = d[1]
            continue
        v = re.match(r"""(#?)([A-Z][A-Z0-9_]*)=("[^"]*"|'[^']*'|[^\s#]*)\s*(?:#\s*(.*))?$""", line)
        if v:
            out.append(Var(v[2], v[3].strip("\"'"), (v[4] or "").strip(), doc, bool(v[1])))
    return out


def doc_applies(docname, env, docs_dir=HERE):
    """A doc's feature conditions hold (a missing variable is what we are about to ask for)."""
    path = docs_dir / docname
    if not path.is_file():
        return True
    req = apply.parse_doc(path).requires
    return apply.holds(",".join(c for c in req.split(",") if "feature:" in c), env)


# --------------------------------------------------------------------------- the env file

def load_env(path):
    try:
        return apply.read_env(path)
    except OSError:
        return {}


def quote(value):
    if re.fullmatch(r"[\w./:@%+,=-]*", value):
        return value
    if re.fullmatch(r"[\w./:@%+,= -]*", value):
        return f'"{value}"'
    return shlex.quote(value)


def render_env(env, ref):
    """The whole file: the reference's order and help, empty values left out."""
    lines = ["# The server description, written by configure.py (see 000-server.md).", ""]
    done, group = set(), None
    for var in ref:
        done.add(var.name)
        value = env.get(var.name, "")
        if var.name == "FEATURES" or not value:
            continue
        if var.doc != group:
            group = var.doc
            lines += ["", f"# {group}"] if len(lines) > 2 else [f"# {group}"]
        line = f"{var.name}={quote(value)}"
        lines.append(line.ljust(40) + f"  # {var.help}" if var.help else line)
    rest = [k for k in env if k not in done and k != "FEATURES" and env[k]]
    if rest:
        lines += ["", "# not in the reference (000-server.md), kept as they were"]
        lines += [f"{k}={quote(env[k])}" for k in rest]
    lines += ["", "# the optional parts: ./configure.py --features", f'FEATURES="{env.get("FEATURES", "")}"', ""]
    return "\n".join(lines)


def write_private(path, text):
    """Atomically, mode 0600, the previous version kept as <file>.prev."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        prev = path.with_name(path.name + ".prev")
        shutil.copyfile(path, prev)
        os.chmod(prev, 0o600)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")  # created 0600
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


# --------------------------------------------------------------------------- wpa_supplicant

def wpa_psk(ssid, password):
    """What wpa_passphrase prints: the key itself, so the password is not stored."""
    return hashlib.pbkdf2_hmac("sha1", password.encode(), ssid.encode(), 4096, 32).hex()


def wpa_ssid(ssid):
    return f'"{ssid}"' if ssid.isprintable() and '"' not in ssid else ssid.encode().hex()


class WpaConf:
    """The venue networks file: header lines and network={} blocks, kept as written."""

    def __init__(self, text=""):
        self.header, self.blocks, block = [], [], None
        for line in text.splitlines():
            if block is None and re.match(r"\s*network\s*=\s*\{", line):
                block = [line]
            elif block is not None:
                block.append(line)
                if line.strip() == "}":
                    self.blocks.append(block)
                    block = None
            else:
                self.header.append(line)
        while self.header and not self.header[-1].strip():
            self.header.pop()

    @staticmethod
    def field(block, key):
        for line in block:
            m = re.match(rf"\s*{key}=(.*)", line)
            if m:
                v = m[1].strip()
                if v.startswith('"') and v.endswith('"'):
                    return v[1:-1]
                if key == "ssid" and re.fullmatch(r"[0-9a-fA-F]+", v):
                    return bytes.fromhex(v).decode(errors="replace")
                return v
        return ""

    def networks(self):
        return [(self.field(b, "ssid"), int(self.field(b, "priority") or 0)) for b in self.blocks]

    def remove(self, ssid):
        self.blocks = [b for b in self.blocks if self.field(b, "ssid") != ssid]

    def add(self, ssid, security, password="", hidden=False, priority=None):
        if priority is None:
            priority = max([p for _, p in self.networks()] + [0]) + 1
        lines = ["network={", f"    ssid={wpa_ssid(ssid)}"]
        if hidden:
            lines.append("    scan_ssid=1")
        if security == "open":
            lines.append("    key_mgmt=NONE")
        elif security == "sae":
            # WPA3 only: SAE needs the password itself, a hash does not work
            lines += ["    key_mgmt=SAE", f'    sae_password="{password}"', "    ieee80211w=2"]
        else:
            lines.append(f"    psk={wpa_psk(ssid, password)}")
        lines += [f"    priority={priority}", "}"]
        self.remove(ssid)
        self.blocks.append(lines)

    def set_priority(self, ssid, priority):
        for b in self.blocks:
            if self.field(b, "ssid") == ssid:
                b[:] = [ln for ln in b if not re.match(r"\s*priority=", ln)]
                b.insert(len(b) - 1, f"    priority={priority}")

    def render(self, country):
        header = self.header or ["ctrl_interface=/run/wpa_supplicant", "update_config=1"]
        header = [ln for ln in header if not re.match(r"\s*country=", ln)]
        out = ([f"country={country}"] if country else []) + header
        for b in self.blocks:
            out += [""] + b
        return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- hardware

def run_cmd(args, timeout=60):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


@dataclass
class Nic:
    name: str
    mac: str
    driver: str = ""
    model: str = ""
    speed: int = 0      # Mb/s, 0 = the NIC reports none
    link: object = None  # True/False, None = interface down (unknown)
    wireless: bool = False
    phy: str = ""

    def line(self):
        link = {True: "link up", False: "no link", None: "down"}[self.link]
        speed = f"{self.speed} Mb/s" if self.speed else "no speed"
        return f"{self.mac}  {self.driver or '?'}  {link}  {speed}  {self.model}".rstrip()


@dataclass
class Channel:
    number: int
    freq: float
    flags: set

    @property
    def band(self):
        return "2.4" if self.freq < 3000 else "5" if self.freq < 5925 else "6"

    @property
    def ap_ok(self):
        blocked = {"disabled", "no ir", "passive scanning", "no ibss", "radar detection"}
        return not (self.flags & blocked) and self.band != "6" and self.number != 14


@dataclass
class Radio:
    phy: str
    ap: bool = False
    channels: dict = field(default_factory=dict)  # MHz -> Channel (numbers repeat across bands)
    max_channels: int = 1

    def ap_channels(self):
        return [c for c in self.channels.values() if c.ap_ok]

    def bands(self):
        return sorted({c.band for c in self.channels.values() if "disabled" not in c.flags})


@dataclass
class Bss:
    bssid: str
    ssid: str = ""
    freq: float = 0
    signal: float = -100
    security: str = "open"  # open, psk, sae, eap, wep: how the network block is written
    kind: str = "open"      # what to show: open, WPA, WPA2, WPA2/WPA3, WPA3, Enterprise, WEP

    @property
    def band(self):
        return "2.4 GHz" if self.freq < 3000 else "5 GHz" if self.freq < 5925 else "6 GHz"

    @property
    def strength(self):
        """The signal in percent: -100 dBm and below is 0, -50 and above is 100."""
        return max(0, min(100, int(2 * (self.signal + 100))))

    @property
    def bars(self):
        n = 1 + min(3, self.strength // 25)
        return "▂▄▆█"[:n] + " " * (4 - n)

    @property
    def channel(self):
        return freq_channel(self.freq)


def freq_channel(f):
    if 2412 <= f <= 2472:
        return int((f - 2407) // 5)
    if f == 2484:
        return 14
    if 5000 < f < 5925:
        return int((f - 5000) // 5)
    if f >= 5925:
        return int((f - 5950) // 5)
    return 0


def parse_phy(phy, text):
    radio = Radio(phy)
    modes = re.search(r"Supported interface modes:\n((?:\s+\* .*\n)+)", text)
    radio.ap = bool(modes and re.search(r"\* AP$", modes[1], re.M))
    for m in re.finditer(r"\*\s+(\d+(?:\.\d+)?)\s+MHz\s+\[(\d+)\](.*)", text):
        flags = set()
        for group in re.findall(r"\(([^)]*)\)", m[3]):
            if "dBm" not in group:
                flags |= {f.strip().lower() for f in group.split(",")}
        radio.channels[float(m[1])] = Channel(int(m[2]), float(m[1]), flags)
    combos = [int(n) for n in re.findall(r"#channels\s*<=\s*(\d+)", text)]
    radio.max_channels = max(combos) if combos else 1
    return radio


def parse_scan(text):
    out = []
    for chunk in re.split(r"^(?=BSS [0-9a-f]{2}:)", text, flags=re.M):
        m = re.match(r"BSS ([0-9a-f:]{17})", chunk)
        if not m:
            continue
        b = Bss(m[1])
        if f := re.search(r"^\s*freq:\s*([\d.]+)", chunk, re.M):
            b.freq = float(f[1])
        if s := re.search(r"^\s*signal:\s*(-?[\d.]+)", chunk, re.M):
            b.signal = float(s[1])
        if s := re.search(r"^\s*SSID: ?(.*)$", chunk, re.M):
            raw = re.sub(rb"\\x([0-9a-fA-F]{2})", lambda x: bytes([int(x[1], 16)]), s[1].encode())
            b.ssid = raw.decode(errors="replace")
        suites = " ".join(re.findall(r"Authentication suites: (.*)", chunk))
        rsn = re.search(r"^\s*RSN:", chunk, re.M)
        if rsn or re.search(r"^\s*WPA:", chunk, re.M):
            if "PSK" in suites:
                b.security = "psk"
                b.kind = "WPA2/WPA3" if "SAE" in suites else "WPA2" if rsn else "WPA"
            elif "SAE" in suites:
                b.security, b.kind = "sae", "WPA3"
            else:
                b.security, b.kind = "eap", "Enterprise"
        elif re.search(r"^\s*capability:.*\bPrivacy\b", chunk, re.M):
            b.security, b.kind = "wep", "WEP"
        out.append(b)
    return out


class Hardware:
    def __init__(self, sysfs="/sys/class/net", run=run_cmd):
        self.sysfs, self.run = Path(sysfs), run

    def _read(self, path):
        try:
            return Path(path).read_text().strip()
        except OSError:
            return None

    def nics(self):
        """Physical network cards (lo, bonds, bridges and other virtual devices have no device/)."""
        perm = {}
        out = self.run(["ip", "-j", "link", "show"])
        for link in json.loads(out) if out else []:
            if link.get("permaddr"):  # only shown when it differs, e.g. a bond member
                perm[link["ifname"]] = link["permaddr"]
        nics = []
        for d in sorted(self.sysfs.iterdir()) if self.sysfs.is_dir() else []:
            if not (d / "device").exists():
                continue
            nic = Nic(d.name, (perm.get(d.name) or self._read(d / "address") or "").lower())
            try:
                nic.driver = os.path.basename(os.readlink(d / "device" / "driver"))
            except OSError:
                pass
            speed = self._read(d / "speed")
            nic.speed = int(speed) if speed and speed.lstrip("-").isdigit() and int(speed) > 0 else 0
            carrier = self._read(d / "carrier")
            nic.link = {"1": True, "0": False}.get(carrier)
            nic.wireless = (d / "wireless").exists() or (d / "phy80211").exists()
            nic.phy = self._read(d / "phy80211" / "name") or ""
            props = self.run(["udevadm", "info", "-q", "property", "-p", str(d)]) or ""
            m = re.search(r"^ID_MODEL_FROM_DATABASE=(.*)$", props, re.M) or re.search(r"^ID_MODEL=(.*)$", props, re.M)
            nic.model = m[1] if m else ""
            nics.append(nic)
        return nics

    def radio(self, phy):
        out = self.run(["iw", "phy", phy, "info"])
        return parse_phy(phy, out) if out else None

    def scan(self, iface):
        """Networks in reach; None when the card cannot scan (busy in AP mode, not root)."""
        self.run(["ip", "link", "set", iface, "up"])
        for _ in range(3):
            out = self.run(["iw", "dev", iface, "scan"], timeout=30)
            if out is not None:
                return parse_scan(out)
            time.sleep(1)
        return None

    def set_country(self, country):
        self.run(["iw", "reg", "set", country])

    def blink(self, iface, seconds=10):
        return self.run(["ethtool", "-p", iface, str(seconds)], timeout=seconds + 5) is not None

    def link_state(self, name):
        """(link, speed) now: link True/False, None = interface down; speed 0 = none reported."""
        carrier, speed = self._read(self.sysfs / name / "carrier"), self._read(self.sysfs / name / "speed")
        speed = int(speed) if speed and speed.lstrip("-").isdigit() and int(speed) > 0 else 0
        return {"1": True, "0": False}.get(carrier), speed

    def carriers(self, names):
        return {n: self._read(self.sysfs / n / "carrier") for n in names}

    def set_up(self, iface, up=True):
        self.run(["ip", "link", "set", iface, "up" if up else "down"])


def countries(path="/usr/share/zoneinfo/iso3166.tab"):
    """Country code -> name (tzdata's list); empty when it is missing."""
    out = {}
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if line and not line.startswith("#") and "\t" in line:
                code, name = line.split("\t", 1)
                out[code.strip()] = name.strip()
    except OSError:
        pass
    return out


def tz_country():
    """The country of the configured time zone (zone.tab), as a wifi regulatory domain."""
    zone = None
    try:
        zone = Path("/etc/timezone").read_text().strip()
    except OSError:
        try:
            zone = os.readlink("/etc/localtime").split("zoneinfo/", 1)[1]
        except (OSError, IndexError):
            return ""
    try:
        for line in Path("/usr/share/zoneinfo/zone.tab").read_text().splitlines():
            parts = line.split("\t")
            if len(parts) >= 3 and parts[2] == zone:
                return parts[0]
    except OSError:
        pass
    return ""


def rank_channels(radio, bss):
    """The access point's usable channels, quietest first, with the recommended one on top.

    Crowding: every network nearby counts by its signal (-50 dBm = 1, -100 dBm = 0), on
    2.4 GHz also on the channels it overlaps (4 to either side, less the further away).
    Recommended: the quietest 5 GHz channel without radar detection (party clients sit
    near the AP), else the quietest of 1, 6 and 11 on 2.4 GHz."""
    def crowd(ch):
        score, count = 0.0, 0
        for b in bss or []:
            weight = max(0.0, min(1.0, (b.signal + 100) / 50))
            if ch.band == "2.4" and b.freq < 3000:
                overlap = max(0, 5 - abs(b.channel - ch.number)) / 5
            else:
                overlap = 1.0 if b.channel == ch.number else 0.0
            score += weight * overlap
            count += b.channel == ch.number
        return score, count

    rows = []
    for ch in sorted(radio.ap_channels(), key=lambda c: c.number):
        score, count = crowd(ch)
        preferred = ch.band == "5" or ch.number in (1, 6, 11)
        rows.append({"channel": ch.number, "band": ch.band, "hw_mode": "g" if ch.band == "2.4" else "a",
                     "networks": count, "score": score, "preferred": preferred})
    best = sorted([r for r in rows if r["preferred"]],
                  key=lambda r: (r["band"] != "5", round(r["score"], 1), r["channel"]))
    rest = sorted([r for r in rows if not best or r is not best[0]],
                  key=lambda r: (not r["preferred"], round(r["score"], 1), r["channel"]))
    if best:
        best[0]["recommended"] = True
        return [best[0]] + rest
    return rest


def passphrase():
    """Pronounceable and long enough: three six-letter syllable groups and two digits (~60 bits)."""
    cons, vows = "bdfghkmnprstvz", "aeiou"
    group = lambda: "".join(secrets.choice(cons) + secrets.choice(vows) for _ in range(3))  # noqa: E731
    return f"{group()}-{group()}-{group()}{secrets.randbelow(90) + 10}"


# --------------------------------------------------------------------------- dialogs

BACK = "<"  # a menu's default answer that means: leave it (the scripted and plain answer for Esc)


def separator(n=0):
    """A menu row that only separates; choosing it does nothing."""
    return (f"sep{n}", "─" * 40)


class Back(Exception):
    """Cancel/Esc: back to the previous screen."""


class Whiptail:
    def __init__(self):
        self.cols, self.rows = shutil.get_terminal_size((80, 24))

    def _size(self, text, items=0, extra=7):
        w = max(50, min(self.cols - 4, 100))
        lines = sum(max(1, -(-len(ln) // (w - 4))) for ln in text.split("\n"))
        h = min(self.rows - 2, lines + items + extra)
        return h, w, max(1, min(items, h - lines - extra))

    @staticmethod
    def _fit(items, w, mark):
        """Shortens labels that would overflow the box (newt then draws over its border)."""
        tag = max((len(it[0]) for it in items), default=0)
        room = w - 10 - mark - tag
        return [(it[0], it[1] if len(it[1]) <= room else it[1][:room - 1] + "…") + tuple(it[2:])
                for it in items]

    def _run(self, title, args, ok=(0,)):
        r = subprocess.run(["whiptail", "--backtitle", BACKTITLE, "--title", title] + args,
                           stderr=subprocess.PIPE, text=True)
        if r.returncode not in ok:
            raise Back()
        return r.returncode, r.stderr

    def info(self, key, title, text):
        h, w, _ = self._size(text, 0, 7)
        # --scrolltext only when needed: it draws over the right border and takes the focus
        # from <Ok>, so Enter no longer closes the box
        scroll = ["--scrolltext"] if h >= self.rows - 2 else []
        self._run(title, scroll + ["--msgbox", text, str(h), str(w)], ok=(0, 1, 255))

    def busy(self, title, text, work, seconds):
        """work() in the background while a bar fills over about `seconds` (whiptail's infobox
        would close at once and show the terminal); its result."""
        result = {}

        def run():
            try:
                result["value"] = work()
            except Exception as e:  # handed to the caller below
                result["error"] = e

        h, w, _ = self._size(text, 0, 6)
        bar = subprocess.Popen(["whiptail", "--backtitle", BACKTITLE, "--title", title,
                                "--gauge", text, str(h), str(w), "0"], stdin=subprocess.PIPE, text=True)
        worker = threading.Thread(target=run, daemon=True)
        start = time.time()
        worker.start()
        try:
            while worker.is_alive():
                bar.stdin.write(f"{min(95, int(100 * (time.time() - start) / seconds))}\n")
                bar.stdin.flush()
                worker.join(0.25)
        except BrokenPipeError:
            worker.join()
        finally:
            with contextlib.suppress(OSError):
                bar.stdin.close()
            bar.wait()
        if "error" in result:
            raise result["error"]
        return result.get("value")

    def countdown(self, title, text, seconds, check):
        """A bar running down with the seconds left while check() is polled: its first result,
        None when the time is up; a key pressed is Back. (A gauge has no buttons and leaves the
        keyboard alone, so the keys are read here; whiptail's raw mode makes Ctrl+C one too.)"""
        h, w, _ = self._size(f"{text}\n\n{seconds} s left.", 0, 6)

        def body(left):
            return f"{text}\n\n" + f"{left} s left.".center(w - 4).rstrip()

        tty = sys.stdin.isatty()
        saved = termios.tcgetattr(sys.stdin) if tty else None
        # the text's lines are fixed by the first one: later texts only show that many
        bar = subprocess.Popen(["whiptail", "--backtitle", BACKTITLE, "--title", title,
                                "--gauge", body(seconds), str(h), str(w), "100"],
                               stdin=subprocess.PIPE, text=True)
        end = time.time() + seconds
        try:
            while (now := time.time()) < end:
                result = check()
                if result:
                    return result
                bar.stdin.write(f"XXX\n{int(100 * (end - now) / seconds)}\n{body(math.ceil(end - now))}\nXXX\n")
                bar.stdin.flush()
                if tty and select.select([sys.stdin], [], [], 0.5)[0]:
                    os.read(sys.stdin.fileno(), 64)
                    raise Back()  # a key: stop waiting
                if not tty:
                    time.sleep(0.5)
            return None
        except BrokenPipeError:  # whiptail is gone
            raise Back()
        finally:
            with contextlib.suppress(OSError):
                bar.stdin.close()
            bar.wait()
            if saved:
                termios.tcflush(sys.stdin, termios.TCIFLUSH)  # no key left for the next dialog
                termios.tcsetattr(sys.stdin, termios.TCSADRAIN, saved)

    def text(self, key, title, text):
        h, w, _ = self._size(text, 0, 7)
        if h < self.rows - 2:
            return self.info(key, title, text)
        # longer than the screen: a scrolling box, whose focus is in the text, not on <Ok>
        text = "(arrow keys scroll; Tab, then Enter continues)\n\n" + text
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as f:
            f.write(text)
            f.flush()
            self._run(title, ["--scrolltext", "--textbox", f.name, str(self.rows - 2), str(min(self.cols - 4, 100))],
                      ok=(0, 1, 255))

    def yesno(self, key, title, text, default=True, buttons=None):
        h, w, _ = self._size(text, 0, 7)
        labels = ["--yes-button", buttons[0], "--no-button", buttons[1]] if buttons else []
        scroll = ["--scrolltext"] if h >= self.rows - 2 else []
        rc, _ = self._run(title, labels + scroll + (["--defaultno"] if not default else []) +
                          ["--yesno", text, str(h), str(w)], ok=(0, 1))
        return rc == 0

    def menu(self, key, title, text, items, default=BACK, tags=True, cursor=None, buttons=("Select", "Back")):
        """OK runs the highlighted row (as Enter does), the other button is Back."""
        h, w, lh = self._size(text, len(items))
        back = {}
        if tags:  # a separator's own name would show: a line in that column too (unique per row)
            width = max(len(t) for t, _ in items)
            for i, (t, _) in enumerate([it for it in items if it[0].startswith("sep")]):
                back["─" * (width - i)] = t
            shown = {v: k for k, v in back.items()}
            items = [(shown.get(t, t), l) for t, l in items]
        items = self._fit(items, w, 0) if tags else [(t, l[:w - 10]) for t, l in items]
        cursor = cursor or (default if default != BACK else None)
        args = ([] if tags else ["--notags"]) + (["--default-item", cursor] if cursor else [])
        args += ["--ok-button", buttons[0], "--cancel-button", buttons[1]]
        args += ["--menu", text, str(h), str(w), str(lh)] + [x for it in items for x in it]
        choice = self._run(title, args)[1].strip()
        return back.get(choice, choice)

    def checklist(self, key, title, text, items):
        h, w, lh = self._size(text, len(items))
        items = self._fit(items, w, 4)
        args = ["--separate-output", "--checklist", text, str(h), str(w), str(lh)]
        args += [x for tag, label, on in items for x in (tag, label, "ON" if on else "OFF")]
        return self._run(title, args)[1].split()

    def radiolist(self, key, title, text, items, selected=None):
        h, w, lh = self._size(text, len(items))
        items = self._fit(items, w, 4)
        args = ["--radiolist", text, str(h), str(w), str(lh)]
        args += [x for tag, label in items for x in (tag, label, "ON" if tag == selected else "OFF")]
        out = self._run(title, args)[1].strip()
        return out or selected

    def input(self, key, title, text, default="", password=False):
        h, w, _ = self._size(text, 0, 8)
        kind = "--passwordbox" if password else "--inputbox"
        return self._run(title, [kind, text, str(h), str(w)] + ([] if password else [default]))[1].rstrip("\n")


class Plain:
    """Numbered prompts on a plain terminal: < goes back."""

    def _ask(self, prompt):
        try:
            answer = input(prompt).strip()
        except EOFError:  # Ctrl+D: the same as Ctrl+C
            raise KeyboardInterrupt
        if answer == "<":
            raise Back()
        return answer

    def info(self, key, title, text):
        print(f"\n== {title}\n{text}")
        self._ask("[enter] ")

    def busy(self, title, text, work, seconds):
        print(f"\n== {title}\n{text}")
        return work()

    def countdown(self, title, text, seconds, check):
        print(f"\n== {title}\n{text} (Ctrl+C stops waiting)")
        end = time.time() + seconds
        try:
            while time.time() < end:
                result = check()
                if result:
                    return result
                time.sleep(0.5)
        except KeyboardInterrupt:
            print()
            raise Back()
        return None

    def text(self, key, title, text):
        self.info(key, title, text)

    def yesno(self, key, title, text, default=True, buttons=None):
        print(f"\n== {title}\n{text}")
        a = self._ask("[Y/n] " if default else "[y/N] ").lower()
        return default if not a else a.startswith("y")

    def menu(self, key, title, text, items, default=BACK, tags=True, cursor=None, buttons=("Select", "Back")):
        print(f"\n== {title}\n{text}")
        rows = [it for it in items if not it[0].startswith("sep")]
        for tag, label in items:
            if tag.startswith("sep"):
                print("     " + label)
            else:
                i = rows.index((tag, label)) + 1
                print(f" {i:2}) {(tag + '  ') if tags else ''}{label}{'  <' if tag == default else ''}")
        while True:
            a = self._ask(f"choice (< {buttons[1].lower()}): ")
            if not a and default:
                if default == BACK:
                    raise Back()
                return default
            if a.isdigit() and 1 <= int(a) <= len(rows):
                return rows[int(a) - 1][0]
            if a in [t for t, _ in rows]:
                return a

    def radiolist(self, key, title, text, items, selected=None):
        return self.menu(key, title, text, items, selected, buttons=("Select", "Cancel"))

    def checklist(self, key, title, text, items):
        on = {tag for tag, _, o in items if o}
        while True:
            print(f"\n== {title}\n{text}")
            for i, (tag, label, _) in enumerate(items, 1):
                print(f" {i:2}) [{'x' if tag in on else ' '}] {tag}  {label}")
            a = self._ask("numbers to toggle, enter when done (< back): ")
            if not a:
                return [t for t, _, _ in items if t in on]
            for n in a.replace(",", " ").split():
                if n.isdigit() and 1 <= int(n) <= len(items):
                    on ^= {items[int(n) - 1][0]}

    def input(self, key, title, text, default="", password=False):
        print(f"\n== {title}\n{text}")
        if password:
            try:
                return getpass.getpass("(hidden): ")
            except EOFError:
                raise SystemExit(1)
        a = self._ask(f"[{default}] " if default else "> ")
        return a or default


class Scripted:
    """Answers from a dict (key -> answer, or a list of answers for a repeated question);
    a question without an answer gets its default, "<" is Esc. Every question is printed."""

    def __init__(self, answers):
        self.answers, self.asked = answers, {}

    def _get(self, key, default, sequence=True):
        self.asked[key] = self.asked.get(key, 0) + 1
        if self.asked[key] > 50:
            raise SystemExit(f"--answers: question {key} keeps coming back (a check fails?)")
        v = self.answers.get(key, default)
        # a checklist's answer is a list itself: answers to it in turn are a list of lists (or "<")
        if isinstance(v, list) and (sequence or (v and (v[0] == "<" or isinstance(v[0], list)))):
            v = v.pop(0) if v else default
        print(f"[{key}] {v if not (isinstance(v, str) and 'pass' in key) else '***'}")
        if v == "<":
            raise Back()  # Esc/Cancel, as in the plain prompts
        return v

    def info(self, key, title, text):
        print(f"--- {title}\n{text}")

    def busy(self, title, text, work, seconds):
        print(f"... {title}: {text}")
        return work()

    def countdown(self, title, text, seconds, check):
        print(f"... {title}: {text}")
        return check()

    def text(self, key, title, text):
        print(f"--- {title}\n{text}")

    def yesno(self, key, title, text, default=True, buttons=None):
        return bool(self._get(key, default))

    def menu(self, key, title, text, items, default=BACK, tags=True, cursor=None, buttons=None):
        return self._get(key, default)

    def radiolist(self, key, title, text, items, selected=None):
        return self._get(key, selected)

    def checklist(self, key, title, text, items):
        return list(self._get(key, [t for t, _, on in items if on], sequence=False))

    def input(self, key, title, text, default="", password=False):
        return str(self._get(key, default))


# --------------------------------------------------------------------------- the wizard

class Wizard:
    def __init__(self, ui, hw, env_path, out_path, wpa_path, docs_dir=HERE, root=None):
        self.ui, self.hw, self.docs_dir = ui, hw, docs_dir
        self.env_path, self.out_path, self.wpa_path = Path(env_path), Path(out_path), Path(wpa_path)
        self.root = os.geteuid() == 0 if root is None else root
        self.old = load_env(env_path)
        self.env = dict(self.old)
        self.env.setdefault("BOND_MODE", "balance-tlb")
        if "WAN_MAC" in self.env:  # from before several uplinks: the one uplink
            wan = self.env.pop("WAN_MAC")
            if not self.env.get("WAN_MACS"):
                self.env["WAN_MACS"] = wan
        self.feats = scan_features(docs_dir)
        self.ref = scan_env_reference(docs_dir / "000-server.md")
        try:
            self.wpa = WpaConf(self.wpa_path.read_text())
            self.wpa_old = self.wpa.networks()
        except OSError:
            self.wpa, self.wpa_old = WpaConf(), []
        self.wpa_changed = False
        self.nics = hw.nics()
        self.radios = {}
        self.scans = {}

    # helpers
    def features(self):
        return self.env.get("FEATURES", "").split()

    def set_feature(self, name, on):
        fs = [f for f in self.features() if f != name] + ([name] if on else [])
        self.env["FEATURES"] = " ".join(with_needs(fs, self.feats))

    def wired(self):
        return [n for n in self.nics if not n.wireless and n.driver not in TETHER_DRIVERS]

    def wifi(self):
        return [n for n in self.nics if n.wireless]

    def by_mac(self, mac):
        return next((n for n in self.nics if n.mac == mac.lower()), None)

    def nic_table(self, nics):
        return "\n".join(f"{n.name:<12} {n.line()}" for n in nics) or "(none found)"

    # screens
    def run(self):
        """The main screen: the sections, and "Review and write". Only the summary writes."""
        cursor = "network"
        while True:
            items = self.main_items()
            keys = [t for t, _ in items if not t.startswith("sep")]
            try:
                choice = self.ui.menu("main", "LAN Party Configuration", self.main_text(), items,
                                      cursor, tags=False, buttons=("Select", "Quit"))
            except Back:
                if self.quit_ok():
                    raise KeyboardInterrupt  # main(): "Cancelled: nothing written."
                continue
            if choice.startswith("sep"):
                cursor = "review"  # the row below it
            elif choice == "review":
                failed = self.check()
                if failed:
                    cursor = failed
                    continue
                with contextlib.suppress(Back):  # Back on the summary: here again
                    self.summary()
                    return 0
            elif choice in self.sections():
                with contextlib.suppress(Back):  # Back leaves a section, keeping what was done there
                    self.sections()[choice]()
                keys = [t for t, _ in self.main_items() if not t.startswith("sep")]
                cursor = keys[min(keys.index(choice) + 1, len(keys) - 1)]  # on to the next one

    def sections(self):
        return {"network": self.wired_screen, "wifi": self.wifi_screen,
                "features": self.features_screen, "values": self.values_screen}

    def main_text(self):
        loaded = (f"Currently loaded: {self.env_path}" if self.old
                  else f"Currently loaded: nothing ({self.env_path} does not exist yet)")
        lines = [loaded]
        if self.out_path != self.env_path:
            lines.append(f"Writes: {self.out_path}")
        lines.append("Use sudo ./apply.py to persist changes.")
        if not self.root:
            lines.append("Not running as root: no wifi scans, no blinking port LEDs.")
        return "\n".join(lines)

    def main_items(self):
        net = f"LAN {self.names('LAN_MACS', 'partylan')}, uplink {self.names('WAN_MACS', 'partywan')}"
        wifi = [f"{what} {self.name_of(self.env[key])}" for key, what in (("WIFI_MAC", "wifi uplink"), ("AP_MAC", "AP"))
                if self.env.get(key)]
        items = [("network", f"Network Setup       {', '.join([net] + wifi)}")]
        if wifi:
            missing = self.wifi_missing()
            items.append(("wifi", f"Wifi Setup          {'missing: ' + ', '.join(missing) if missing else 'set'}"))
        shown = [f for f in self.features() if f not in WIFI_FEATURES]
        items.append(("features", f"Feature Selection   {' '.join(shown) or 'none'}"))
        if self.value_vars():
            unset = [v.name for v in self.value_vars() if not self.env.get(v.name) and not v.optional]
            items.append(("values", f"Settings            {'missing: ' + ', '.join(unset) if unset else 'set'}"))
        return items + [separator(), ("review", "Review and write")]

    def wpa_dirty(self):
        """The uplink's wpa_supplicant file needs writing: its networks or its country changed."""
        return self.wpa_changed or (self.wpa_path.exists()
                                    and self.old.get("WIFI_COUNTRY", "") != self.env.get("WIFI_COUNTRY", ""))

    def quit_ok(self):
        if not (self.changed_keys() or self.wpa_changed):
            return True
        try:
            return self.ui.yesno("quit", "Quit", "Quit without writing? The changes are lost.", default=False)
        except Back:
            return False

    def check(self):
        """The sections' checks before the summary: the section of the first that fails."""
        for section, ok in (("network", self.wired_ok), ("wifi", self.wifi_ok)):
            try:
                if not ok():
                    return section
            except Back:
                return section
        return None

    # ---- wired
    def macs(self, key):
        return self.env.get(key, "").lower().split()

    def name_of(self, mac):
        n = self.by_mac(mac)
        return n.name if n else f"{mac} (not found)"

    def names(self, key, prefix):
        """The cards of LAN_MACS or WAN_MACS: their name now, and after the reboot where it differs."""
        out = []
        for i, mac in enumerate(self.macs(key)):
            n, new = self.by_mac(mac), f"{prefix}{i}"
            out.append(f"{mac} (not found)" if not n else new if n.name == new else f"{n.name}->{new}")
        return " ".join(out) or "none"

    def role(self, nic):
        mac = nic.mac
        if mac in self.macs("LAN_MACS"):
            return "lan"
        if mac in self.macs("WAN_MACS"):
            return "wan"
        if mac and mac == self.env.get("WIFI_MAC", "").lower():
            return "uplink"
        if mac and mac == self.env.get("AP_MAC", "").lower():
            return "ap"
        return "none"

    def role_text(self, nic):
        role = self.role(nic)
        if role == "wan" and len(self.macs("WAN_MACS")) > 1:
            return f"Uplink {self.macs('WAN_MACS').index(nic.mac) + 1}"
        return {"lan": "LAN", "wan": "Uplink", "uplink": "Uplink (wifi)", "ap": "Access point",
                "none": "not used"}[role]

    def cards(self):
        """The cards to give roles: wired and wifi (a tethered phone needs none), and the
        configured ones that are not here (gone, or another machine's)."""
        here = [n for n in self.nics if n.wireless or n.driver not in TETHER_DRIVERS]
        wifi = {self.env.get("WIFI_MAC", "").lower(), self.env.get("AP_MAC", "").lower()} - {""}
        gone = [m for m in self.macs("LAN_MACS") + self.macs("WAN_MACS") + sorted(wifi) if not self.by_mac(m)]
        return here + [Nic("(not found)", m, wireless=m in wifi) for m in dict.fromkeys(gone)]

    def link_text(self, nic):
        if nic.name == "(not found)":
            return "not in this machine"
        if nic.wireless:
            r = self.radio_of(nic)
            return "wifi" + (", AP-capable" if r and r.ap else "")
        if nic.link is None:
            return "down"
        if not nic.link:
            return "no cable"
        return f"link up  {f'{nic.speed} Mb/s' if nic.speed else 'no speed'}"

    def card_row(self, nic):
        return f"{nic.name:<11} {nic.mac}  {self.link_text(nic):<20} {self.role_text(nic)}"

    def wired_screen(self):
        virtual = [n for n in self.wired() if not n.speed and n.driver in VIRTUAL_DRIVERS]
        if virtual and "LAN_SPEED" not in self.old and not self.env.get("LAN_SPEED"):
            self.env["LAN_SPEED"] = "1G"  # suggested: shown in the menu, can be undone
        last = None
        while True:
            for n in self.nics:  # the list shows the links as they are now
                if not n.wireless:
                    n.link, n.speed = self.hw.link_state(n.name)
            cards = self.cards()
            items = [(f"card:{n.mac}", self.card_row(n)) for n in cards] + [
                separator(),
                ("mode", f"Bond mode            {self.env.get('BOND_MODE') or 'balance-tlb'}"),
                ("speed", f"Link speed           {self.env.get('LAN_SPEED') or 'negotiated (real hardware)'}"),
                separator(1),
                ("plug", "Find a card: plug a cable in or out"),
            ]
            text = ("Pick a card to give it a role. LAN cards form the bond partybond, bridged as "
                    "partylan (10.10.0.1/24); uplinks take over from each other in their order. "
                    "A tethered phone needs no setting (partyusb).")
            choice = last = self.ui.menu("network", "Network Setup", text, items, cursor=last, tags=False)
            if choice.startswith("sep"):
                last = "mode" if choice == "sep0" else "plug"  # the row below it
            # Esc/Cancel in a dialog opened from here comes back to this menu
            with contextlib.suppress(Back):
                if choice.startswith("card:"):
                    self.card_dialog(next(n for n in cards if n.mac == choice[5:]))
                elif choice == "mode":
                    self.env["BOND_MODE"] = self.ui.radiolist(
                        "network.mode", "Bond mode", "How the LAN ports share the traffic:",
                        BOND_MODES, self.env.get("BOND_MODE") or "balance-tlb")
                elif choice == "speed":
                    note = (f"These report no speed: {', '.join(n.name for n in virtual)}.\n" if virtual else "")
                    v = self.ui.radiolist(
                        "network.speed", "Link speed",
                        note + "balance-tlb and 802.3ad need each port's speed. Real cards negotiate it; "
                        "virtual ones (VMs) report none, and the bond stays down without LAN_SPEED.",
                        [("auto", "negotiated (real hardware)"), ("1G", "1G, fixed (virtual NICs)")],
                        "1G" if self.env.get("LAN_SPEED") else "auto")
                    self.env["LAN_SPEED"] = "" if v == "auto" else v
                elif choice == "plug":
                    nic = self.identify_plug()
                    if nic:
                        self.card_dialog(nic)

    def card_dialog(self, nic):
        """A card's details and its roles: Select on a role gives it and goes back."""
        while True:
            role, wans = self.role(nic), self.macs("WAN_MACS")
            if nic.wireless:
                r = self.radio_of(nic)
                roles = [("none", "not used"), ("uplink", "Uplink        connects to the venue's wifi")]
                if not r or r.ap:
                    roles.append(("ap", "Access point  party clients join, bridged into the party LAN"))
                details = self.radio_line(nic)
            else:
                lan = [m for m in self.macs("LAN_MACS")]
                at = lan.index(nic.mac) if nic.mac in lan else len(lan)
                wan_at = wans.index(nic.mac) if nic.mac in wans else len(wans)
                roles = [("none", "not used"), ("lan", f"LAN     bonded into the party LAN (partylan{at})"),
                         ("wan", f"Uplink  internet via DHCP (partywan{wan_at}"
                                 + (f", choice {wan_at + 1})" if wans and wans != [nic.mac] else ")"))]
                details = (f"MAC {nic.mac}   driver {nic.driver or '?'}   {nic.model}".rstrip()
                           + f"\nLink: {self.link_text(nic)}")
            items = [(tag, f"({'*' if tag == role else ' '}) {label}") for tag, label in roles]
            extra = []
            if role == "wan" and len(wans) > 1 and wans[0] != nic.mac:
                extra.append(("first", "    Make it the first choice"))
            if not nic.wireless and nic.name != "(not found)":
                extra.append(("blink", "    Blink its LED (10 s)"))
            if extra:
                items += [separator()] + extra
            choice = self.ui.menu(f"card.{nic.name}", nic.name, details, items, cursor=role, tags=False)
            if choice == "blink":
                self.blink(nic)
            elif choice == "first":
                self.env["WAN_MACS"] = " ".join([nic.mac] + [m for m in wans if m != nic.mac])
                return
            elif not choice.startswith("sep"):
                self.set_role(nic, choice)
                return

    def set_role(self, nic, role):
        if role == "ap":
            r = self.radio_of(nic)
            if r and not r.ap:
                self.ui.info("card.noap", "Access point", f"{nic.name} does not support AP mode (iw list).")
                return
        for key in ("LAN_MACS", "WAN_MACS"):
            self.env[key] = " ".join(m for m in self.macs(key) if m != nic.mac)
        for key in ("WIFI_MAC", "AP_MAC"):
            if self.env.get(key, "").lower() == nic.mac:
                self.env[key] = ""
        if role == "lan":
            # partylan0, 1, ... in the order of the list: before the first LAN card listed after it
            order = [n.mac for n in self.cards()]
            lan = self.macs("LAN_MACS")
            pos = next((i for i, m in enumerate(lan) if m in order and nic.mac in order
                        and order.index(m) > order.index(nic.mac)), len(lan))
            self.env["LAN_MACS"] = " ".join(lan[:pos] + [nic.mac] + lan[pos:])
        elif role == "wan":
            self.env["WAN_MACS"] = " ".join(self.macs("WAN_MACS") + [nic.mac])  # the last choice
        elif role == "uplink":
            self.env["WIFI_MAC"] = nic.mac  # one wifi uplink: another card's role ends
        elif role == "ap":
            self.env["AP_MAC"] = nic.mac
            self.env.setdefault("AP_SSID", "lanparty")
        self.set_feature("wifi-uplink", bool(self.env.get("WIFI_MAC")))
        self.set_feature("wifi-ap", bool(self.env.get("AP_MAC")))
        if role in ("uplink", "ap") and not self.env.get("WIFI_COUNTRY"):
            self.pick_country()

    def wired_ok(self):
        lan = self.env.get("LAN_MACS", "").split()
        if not lan:
            self.ui.info("network.check", "LAN ports", "Give at least one card the role LAN.")
            return False
        if len(self.macs("WAN_MACS")) > 10:
            self.ui.info("network.check", "Uplinks", "At most ten wired uplinks.")
            return False
        slow = [n.name for n in self.wired() if n.mac in lan and not n.speed]
        if slow and not self.env.get("LAN_SPEED") and self.env.get("BOND_MODE", "balance-tlb") != "active-backup":
            return self.ui.yesno("network.check.speed", "Link speed",
                                 f"{', '.join(slow)} report no speed (no cable, or virtual). In "
                                 f"{self.env.get('BOND_MODE')} the bond refuses such a port. Continue anyway?",
                                 default=False)
        return True

    def blink(self, nic):
        ok = self.ui.busy("Blink", f"{nic.name} blinks for 10 seconds ...", lambda: self.hw.blink(nic.name, 10), 10)
        if not ok:
            self.ui.info("card.blink.fail", "Blink",
                         "Did not work: needs root and ethtool (apt install ethtool), and not every "
                         "driver can (virtual NICs cannot). Use \"plug a cable\" instead.")

    def identify_plug(self, seconds=20):
        """Waits for a wired card's link to change: that card, if it was exactly one."""
        names = [n.name for n in self.wired()]
        raised = []
        if self.root:
            for name, carrier in self.hw.carriers(names).items():
                if carrier is None:  # down: no carrier to watch until it is up
                    self.hw.set_up(name)
                    raised.append(name)
            time.sleep(2 if raised else 0)
        before = self.hw.carriers(names)

        def ports_changed():
            now = self.hw.carriers(names)
            return {n: now[n] for n in names if now[n] != before[n] and now[n] is not None}

        try:
            changed = self.ui.countdown("Plug a cable", "Plug a cable into a port, or pull one out. Any key stops.",
                                        seconds, ports_changed)
        finally:  # Stop too: the ports raised for watching go down again
            for name in raised:
                self.hw.set_up(name, False)
        if not changed:
            self.ui.info("network.plug.result", "Plug a cable",
                         "No card changed." + ("" if self.root else " (Cards that are down only show with root.)"))
            return None
        for n in self.nics:
            if n.name in changed:
                n.link, n.speed = self.hw.link_state(n.name)
        if len(changed) > 1:
            self.ui.info("network.plug.result", "Plug a cable", "Several cards changed: " + ", ".join(changed))
            return None
        return next(n for n in self.nics if n.name in changed)  # its dialog opens

    # ---- wifi
    def radio_of(self, nic):
        if nic.phy and nic.phy not in self.radios:
            self.radios[nic.phy] = self.hw.radio(nic.phy)
        return self.radios.get(nic.phy)

    def wifi_missing(self):
        out = []
        if (self.env.get("WIFI_MAC") or self.env.get("AP_MAC")) and not self.env.get("WIFI_COUNTRY"):
            out.append("country")
        if self.env.get("AP_MAC"):
            out += [w for k, w in (("AP_PASSPHRASE", "AP passphrase"), ("AP_CHANNEL", "AP channel"))
                    if not self.env.get(k)]
        return out

    def wifi_screen(self):
        uplink, ap = bool(self.env.get("WIFI_MAC")), bool(self.env.get("AP_MAC"))
        if not (uplink or ap):
            return
        last = None
        while True:
            items = [("country", f"Country        {self.env.get('WIFI_COUNTRY') or '(not set)'}")]
            if uplink:
                nets = ", ".join(s for s, _ in self.wpa.networks()) or "none yet"
                items.append(("nets", f"Venue networks {nets}"))
            if ap:
                ch = self.env.get("AP_CHANNEL")
                band = {"g": "2.4 GHz", "a": "5 GHz"}.get(self.env.get("AP_HW_MODE", ""), "")
                items += [("ssid", f"AP name        {self.env.get('AP_SSID') or 'lanparty'}"),
                          ("pass", f"AP passphrase  {'set' if self.env.get('AP_PASSPHRASE') else '(not set)'}"),
                          ("chan", f"AP channel     {ch + ' (' + band + ')' if ch else '(not set)'}")]
            cards = [n for n in self.cards() if self.role(n) in ("uplink", "ap")]
            text = "Wifi cards (roles: Network Setup):\n" + "\n".join(
                f"{self.role_text(n):<14} {self.radio_line(n)}" for n in cards)
            choice = last = self.ui.menu("wifi", "Wifi Setup", text, items, cursor=last, tags=False)
            # Esc/Cancel in a dialog opened from here comes back to this menu
            with contextlib.suppress(Back):
                if choice == "country":
                    self.pick_country()
                elif choice == "nets":
                    self.venue_networks()
                elif choice == "ssid":
                    v = self.ui.input("wifi.ssid", "AP name", "The access point's network name (1-32 characters):",
                                      self.env.get("AP_SSID") or "lanparty")
                    if 1 <= len(v.encode()) <= 32:
                        self.env["AP_SSID"] = v
                elif choice == "pass":
                    self.pick_ap_passphrase()
                elif choice == "chan":
                    self.pick_channel()

    def radio_line(self, nic):
        r = self.radio_of(nic)
        if not r:
            return f"{nic.name:<14} {nic.mac}  {nic.driver}  (iw: no details; apt install iw)"
        bands = "/".join(r.bands()) + " GHz"
        return (f"{nic.name:<14} {nic.mac}  {nic.driver}  {bands}  "
                f"access point: {'yes' if r.ap else 'NO'}  channels at once: {r.max_channels}")

    def pick_country(self):
        """A list of the countries by name (a letter jumps to them), or a code typed in."""
        names, tz = countries(), tz_country()
        current = self.env.get("WIFI_COUNTRY") or tz
        text = "The wifi regulatory domain: it decides which channels and power are legal."
        v = ""
        if names:
            # the name first: whiptail jumps by the first letter of a row's first column; the
            # current country and the time zone's on top, one Enter away
            top = {}  # a row of its own ("Germany (time zone)"): the cursor starts there
            for code, note in ((self.env.get("WIFI_COUNTRY", ""), "current"), (tz, "time zone")):
                if code in names and code not in top.values():
                    top[f"{names[code]} ({note})"] = code
            items = [(tag, code) for tag, code in top.items()] + ([separator()] if top else []) + [
                (name, code) for code, name in sorted(names.items(), key=lambda kv: kv[1])]
            items.append(("Other...", "type a code"))
            choice = separator()[0]
            while choice.startswith("sep"):
                choice = self.ui.menu("wifi.country", "Country", text + " A letter jumps to the "
                                      "countries starting with it.", items,
                                      next(iter(top), names.get(current, BACK)))
            code_of = {name: code for code, name in names.items()} | top
            v = code_of.get(choice) or (choice.upper() if choice.upper() in names else "")
            if choice != "Other..." and not v:
                return
        if not v:
            v = self.ui.input("wifi.country.code", "Country", text + " Two letters, e.g. CH, DE, US."
                              + (f"\nFrom the time zone: {tz}" if tz else ""), current).strip().upper()
        if re.fullmatch(r"[A-Z]{2}", v):
            self.env["WIFI_COUNTRY"] = v
            if self.root:
                self.hw.set_country(v)
                self.radios.clear()  # the allowed channels follow the country
        else:
            self.ui.info("wifi.country.bad", "Country", f"{v!r} is not a two-letter country code.")

    def scan(self, nic):
        if nic.name not in self.scans:
            if not self.root:
                self.scans[nic.name] = None
            else:
                self.scans[nic.name] = self.ui.busy("Wifi", f"Scanning with {nic.name} ...",
                                                    lambda: self.hw.scan(nic.name), 8)
        return self.scans[nic.name]

    def venue_networks(self):
        nic = self.by_mac(self.env["WIFI_MAC"])
        while True:
            items = [(f"net:{s}", f"{s:<28} priority {p}") for s, p in self.wpa.networks()]
            items += [("scan", "Add a network in reach (scan)"), ("hidden", "Add a hidden network")]
            choice = self.ui.menu("wifi.nets", "Venue networks",
                                  "wpa_supplicant joins the highest priority network it can see. "
                                  "Passwords are stored as a key (psk), not as text, where the network allows.",
                                  items, tags=False)
            # Esc/Cancel in a dialog opened from here comes back to this menu
            with contextlib.suppress(Back):
                if choice == "scan":
                    self.add_scanned(nic)
                elif choice == "hidden":
                    ssid = self.ui.input("wifi.hidden.ssid", "Hidden network", "Its name (SSID):")
                    if ssid:
                        sec = self.ui.radiolist("wifi.hidden.security", "Hidden network", "Security:",
                                                [("psk", "WPA2/WPA3 personal (password)"),
                                                 ("sae", "WPA3 only (password)"), ("open", "open")], "psk")
                        self.add_network(ssid, sec, hidden=True)
                elif choice.startswith("net:"):
                    ssid = choice[4:]
                    act = self.ui.menu("wifi.net", ssid, "This network:",
                                       [("priority", "change priority"), ("remove", "remove"), ("back", "back")], "back")
                    if act == "remove":
                        self.wpa.remove(ssid)
                        self.wpa_changed = True
                    elif act == "priority":
                        p = self.ui.input("wifi.net.priority", ssid, "Priority (higher wins):",
                                          str(dict(self.wpa.networks()).get(ssid, 0)))
                        if p.isdigit():
                            self.wpa.set_priority(ssid, int(p))
                            self.wpa_changed = True

    def add_scanned(self, nic):
        found = self.scan(nic)
        if found is None:
            self.ui.info("wifi.scan.fail", "Scan", "Scanning needs root (sudo) and iw; add it as a hidden "
                         "network instead, by name.")
            return
        best = {}
        for b in found:
            if b.ssid and (b.ssid not in best or b.signal > best[b.ssid].signal):
                best[b.ssid] = b
        nets = sorted(best.values(), key=lambda b: -b.signal)
        if not nets:
            self.ui.info("wifi.scan.none", "Scan", "No networks in reach.")
            return
        items = [(f"{i}", f"{b.ssid[:26]:<26} {b.bars} {b.strength:>3}%  {b.band:<7} ch {b.channel:<3}  {b.kind}")
                 for i, b in enumerate(nets)]
        i = self.ui.menu("wifi.scan", "Networks in reach", "Which network?", items, "0", tags=False)
        b = nets[int(i)]
        if b.security in ("eap", "wep"):
            self.ui.info("wifi.scan.manual", "Venue network",
                         f"{b.ssid} uses {'WPA-Enterprise' if b.security == 'eap' else 'WEP'}: write its block "
                         f"by hand into {WPA_CONF} (110-wifi.md has an example).")
            return
        self.add_network(b.ssid, b.security)

    def add_network(self, ssid, security, hidden=False):
        password = ""
        if security != "open":
            while True:
                password = self.ui.input("wifi.password", ssid, "Password:", password=True)
                if security == "sae" and password or 8 <= len(password) <= 63 and password.isascii():
                    break
                self.ui.info("wifi.password.bad", ssid, "A WPA password has 8 to 63 characters.")
        self.wpa.add(ssid, security, password, hidden)
        self.wpa_changed = True

    def pick_ap_passphrase(self):
        how = self.ui.menu("wifi.pass.how", "AP passphrase", "The password party guests type:",
                           [("type", "type one"), ("generate", "generate one")], "generate", tags=False)
        if how == "generate":
            pw = passphrase()
            self.ui.info("wifi.pass.show", "AP passphrase", f"The passphrase is:\n\n    {pw}\n\nWrite it down.")
        else:
            pw = self.ui.input("wifi.pass", "AP passphrase", "8 to 63 characters:", password=True)
            if not (8 <= len(pw) <= 63 and pw.isascii() and pw.isprintable()):
                self.ui.info("wifi.pass.bad", "AP passphrase", "8 to 63 printable ASCII characters.")
                return
        self.env["AP_PASSPHRASE"] = pw

    def pick_channel(self):
        nic = self.by_mac(self.env["AP_MAC"])
        r = self.radio_of(nic)
        if not r:
            self.ui.info("wifi.chan.noiw", "AP channel", "No channel list: iw is missing (apt install iw).")
            return
        found = self.scan(nic)
        rows = rank_channels(r, found)
        if not rows:
            self.ui.info("wifi.chan.none", "AP channel",
                         f"{nic.name} may not open an access point on any channel in {self.env.get('WIFI_COUNTRY')} "
                         "(all marked no-IR, radar or disabled). Check the country.")
            return
        items = []
        for row in rows:
            crowd = f"{row['networks']} networks" if found is not None else "not scanned"
            tag = "recommended" if row.get("recommended") else ("" if row["preferred"] else "overlaps 1/6/11")
            items.append((str(row["channel"]), f"{row['channel']:>3}  {row['band']:>3} GHz  {crowd:<12} {tag}"))
        current = self.env.get("AP_CHANNEL")
        default = current if current in [t for t, _ in items] else items[0][0]
        note = ("" if found is not None else "No scan (needs root, or the card is busy): crowding unknown.\n")
        choice = self.ui.menu("wifi.chan", "AP channel",
                              note + "Channels this card may open an access point on in "
                              f"{self.env.get('WIFI_COUNTRY')}. 5 GHz is quieter; very old devices only "
                              "do 2.4 GHz.", items, default, tags=False)
        row = next(x for x in rows if str(x["channel"]) == choice)
        self.env["AP_CHANNEL"], self.env["AP_HW_MODE"] = str(row["channel"]), row["hw_mode"]

    def wifi_ok(self):
        missing = self.wifi_missing()
        if missing:
            self.ui.info("wifi.check", "Wifi", "Still missing: " + ", ".join(missing))
            return False
        if self.env.get("WIFI_MAC") and not self.wpa.networks():
            return self.ui.yesno("wifi.check.nets", "Wifi", "No venue network yet: the uplink will not "
                                 "connect until one is added. Continue anyway?", default=False)
        return True

    # ---- features
    def features_screen(self):
        current = self.features()
        items = []
        for f in self.feats.values():
            if f.name in WIFI_FEATURES:
                continue
            needs = f" (needs {', '.join(f.needs)})" if f.needs else ""
            items.append((f.name, f"{'/'.join(f.docs)}  {f.desc}{needs}", f.name in current))
        unknown = [f for f in current if f not in self.feats]
        items += [(f, "(no doc declares it)", True) for f in unknown]
        chosen = self.ui.checklist("features", "Feature Selection", "The optional parts (space toggles):", items)
        chosen += [f for f in current if f in WIFI_FEATURES]
        full = with_needs(chosen, self.feats)
        added = [f for f in full if f not in chosen]
        if added:
            self.ui.info("features.needs", "Features", "Also picked, because others need them: " + ", ".join(added))
        self.env["FEATURES"] = " ".join(full)

    # ---- the other values
    def value_vars(self):
        """The values no section handles that the chosen docs use."""
        return [v for v in self.ref if v.name not in HANDLED and doc_applies(v.doc, self.env, self.docs_dir)]

    def value_group(self, var):
        """What a value is for: its doc's feature (requires: feature X), else the doc's name."""
        path = self.docs_dir / var.doc
        req = apply.parse_doc(path).requires if var.doc and path.is_file() else ""
        feature = re.search(r"feature:([\w-]+)", req)
        return feature[1] if feature else re.sub(r"^\d{3}-|\.md$", "", var.doc) or "-"

    def values_screen(self):
        vars_ = self.value_vars()
        if not vars_:
            return
        groups = {v.name: self.value_group(v) for v in vars_}
        width = max(len(g) for g in groups.values())
        last = None
        while True:
            items = []
            for v in vars_:
                value = self.env.get(v.name, "")
                shown = ("set" if value else "") if secret(v.name) else value
                if not value:
                    shown = f"(default: {v.example})" if v.optional and v.example else "(empty)"
                items.append((v.name, f"{groups[v.name]:<{width}}  {v.name:<16} {shown}"))
            choice = last = self.ui.menu("values", "Settings", "Values the chosen docs use, by the feature (or "
                                         "doc) they are for (000-server.md). Empty means left out.", items,
                                         tags=False, cursor=last)
            # Esc/Cancel in a dialog opened from here comes back to this menu
            with contextlib.suppress(Back):
                v = next(x for x in vars_ if x.name == choice)
                title = f"{groups[v.name]}: {v.name}"
                text = f"{v.name} ({v.doc}): {v.help}" + (f"\nExample: {v.example}" if v.example and not secret(v.name) else "")
                if secret(v.name):
                    new = self.ui.input(f"values.{v.name}", title, text + "\nEmpty: keep the current value.",
                                        password=True)
                    if new:
                        self.env[v.name] = new
                else:
                    self.env[v.name] = self.ui.input(f"values.{v.name}", title, text, self.env.get(v.name, "")).strip()

    # ---- summary
    def applying_docs(self, env):
        out = []
        for path in sorted(self.docs_dir.glob("[0-9][0-9][0-9]-*.md")):
            doc = apply.parse_doc(path)
            out.append((path.name, apply.holds(doc.requires, env), doc.requires))
        return out

    def changed_keys(self):
        """Names whose value differs from the env file's; a default filled in is no change."""
        value = lambda env, k: env.get(k) or DEFAULTS.get(k, "")
        return [k for k in dict.fromkeys(list(self.old) + list(self.env)) if value(self.old, k) != value(self.env, k)]

    def changes(self):
        out = []
        for k in self.changed_keys():
            a, b = self.old.get(k, ""), self.env.get(k, "")
            out.append(f"  {k}: changed" if secret(k) else f"  {k}: {a or '(empty)'} -> {b or '(empty)'}")
        return out

    def summary(self):
        text = render_env(self.env, self.ref)
        masked = "\n".join(f"{ln.split('=')[0]}=***".ljust(40) + ("  #" + ln.split("  #", 1)[1] if "  #" in ln else "")
                           if "=" in ln and secret(ln.split("=")[0]) else ln for ln in text.splitlines())
        docs = self.applying_docs(self.env)
        lines = [f"{self.out_path}:", "", masked, "", "Changes:"] + (self.changes() or ["  none"])
        if self.wpa_dirty():
            new = [s for s, _ in self.wpa.networks()]
            old = [s for s, _ in self.wpa_old]
            lines += ["", f"{self.wpa_path}: country {self.env.get('WIFI_COUNTRY') or 'none'}, "
                      f"networks {', '.join(new) or 'none'}"
                      + (f" (removed: {', '.join(s for s in old if s not in new)})" if set(old) - set(new) else "")]
        lines += ["", "Docs that apply:  " + " ".join(n[:3] for n, ok, _ in docs if ok),
                  "Skipped:          " + (" ".join(n[:3] for n, ok, _ in docs if not ok) or "none")]
        if not self.ui.yesno("write", "Summary", "\n".join(lines), buttons=("Write", "Back")):
            raise Back()
        write_private(self.out_path, text)
        if self.wpa_dirty():
            write_private(self.wpa_path, self.wpa.render(self.env.get("WIFI_COUNTRY", "")))
        changed = self.changed_docs(docs)
        if "WAN_MAC" in self.old and "120-firewall.md" in [n for n, ok, _ in docs if ok]:
            # partywan becomes partywan0: the firewall must know it before 100's reboot
            changed = ["120-firewall.md"] + [n for n in changed if n != "120-firewall.md"]
        self.ui.info("done", "Written",
                     f"{self.out_path} is written.\n\nNext, apply it:\n  sudo ./apply.py\n"
                     + (f"or only what changed:\n  sudo ./apply.py {' '.join(changed)}\n\n"
                        if changed and self.old else "\n") +
                     "New network names (100-network.md) take effect after a reboot.")

    def changed_docs(self, docs):
        """The docs a changed value or feature belongs to (all applying docs on a first run)."""
        applying = [n for n, ok, _ in docs if ok]
        if not self.old:
            return applying
        keys = set(self.changed_keys())
        feats = set(self.old.get("FEATURES", "").split()) ^ set(self.env.get("FEATURES", "").split())
        out = set()
        for v in self.ref:
            if v.name in keys and v.doc:
                out.add(v.doc)
        if keys & {"WIFI_MAC", "AP_MAC", "WAN_MAC", "WAN_MACS", "LAN_MACS", "LAN_SPEED", "BOND_MODE"}:
            out.add("100-network.md")
        if "PUBLIC_NAME" in keys:
            out.add("140-dns-dhcp.md")  # the LAN's domain
        for f in feats:
            out |= {n for n in applying for d in self.feats.get(f, Feature(f)).docs if n.startswith(d)}
        if self.wpa_dirty():
            out.add("110-wifi.md")
        if keys:
            out.add("000-server.md")
        return [n for n in applying if n in out]


def print_features(env):
    chosen = env.get("FEATURES", "").split()
    for f in scan_features().values():
        needs = f" (needs {', '.join(f.needs)})" if f.needs else ""
        print(f"{'*' if f.name in chosen else ' '} {f.name:<15} {'/'.join(f.docs):<12} {f.desc}{needs}")
    print("\n* = in FEATURES of this server")


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog=__doc__.split("\n\n", 1)[1])
    p.add_argument("--features", action="store_true", help="list the optional parts and exit")
    p.add_argument("--plain", action="store_true", help="plain prompts instead of whiptail")
    p.add_argument("--output", help="write this file instead of the env file")
    p.add_argument("--wpa", help=f"the venue networks file (default {WPA_CONF}, or next to --output)")
    p.add_argument("--answers", help="JSON file with answers (tests, VMs)")
    args = p.parse_args()

    env_path = os.environ.get("LANPARTY_ENV", "/etc/lanparty/env")
    if args.features:
        print_features(load_env(env_path))
        return 0
    out = Path(args.output) if args.output else Path(env_path)
    wpa = Path(args.wpa) if args.wpa else (out.parent / Path(WPA_CONF).name if args.output else Path(WPA_CONF))
    if not args.output and os.geteuid() != 0:
        p.error(f"writing {env_path} needs root: sudo ./configure.py (or --output FILE)")
    if args.answers:
        ui = Scripted(json.loads(Path(args.answers).read_text()))
    elif args.plain or not shutil.which("whiptail") or not sys.stdin.isatty():
        ui = Plain()
    else:
        ui = Whiptail()
    try:
        return Wizard(ui, Hardware(), env_path, out, wpa).run()
    except KeyboardInterrupt:  # Ctrl+C, Ctrl+D, or Esc on the first screen
        if isinstance(ui, Whiptail):
            subprocess.run(["clear"])  # whiptail killed by Ctrl+C leaves its screen behind
        print("\nCancelled: nothing written.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
