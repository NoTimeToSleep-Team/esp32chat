#!/usr/bin/env python3
"""Access-point and captive-network manager for Local Chat.

Supports both network stacks that exist on Raspberry Pi OS:

* NetworkManager (nmcli, Wi-Fi AP mode, manual IPv4)
* dhcpcd + hostapd (static address in /etc/dhcpcd.conf, dedicated hostapd unit)

DHCP and DNS are always served by our own dnsmasq instance, so the same
address range, lease file and captive DNS rules work on both stacks.  The
script is deliberately standard-library only: it runs before the application
venv exists.

Usage:
    sudo python3 lc_network.py apply
    sudo python3 lc_network.py remove
    sudo python3 lc_network.py status [--json]
    sudo python3 lc_network.py firewall-apply
    sudo python3 lc_network.py firewall-remove
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

APP_ROOT = Path(os.environ.get("APP_ROOT", "/opt/local-chat-server"))
ENV_FILE = APP_ROOT / "config" / "app.env"
HUB_DIR = Path("/etc/lc-hub")
DNSMASQ_CONF = HUB_DIR / "dnsmasq.conf"
HOSTAPD_CONF = HUB_DIR / "hostapd.conf"
NETWORK_ENV = HUB_DIR / "network.env"
STATE_FILE = HUB_DIR / "state.json"
DHCPCD_CONF = Path("/etc/dhcpcd.conf")
DNSMASQ_UNIT = "lc-hub-dnsmasq.service"
HOSTAPD_UNIT = "lc-hub-hostapd.service"
FIREWALL_UNIT = "lc-hub-firewall.service"
PORTAL_UNIT = "lc-captive-portal.service"
NM_CONNECTION = "lc-hub"
NM_CONF_DIR = Path("/etc/NetworkManager/conf.d")

MARK_BEGIN = "# LC-HUB BEGIN"
MARK_END = "# LC-HUB END"


def log(message: str) -> None:
    print(f"[lc-network] {message}", flush=True)


def fail(message: str) -> None:
    raise SystemExit(f"[lc-network] ERROR: {message}")


def run(
    cmd: list[str],
    *,
    timeout: float = 30.0,
    check: bool = True,
    quiet: bool = False,
) -> subprocess.CompletedProcess:
    shown = []
    redact_next = False
    for arg in cmd:
        if redact_next:
            shown.append("***")
            redact_next = False
            continue
        shown.append(arg)
        if arg == "wifi-sec.psk":
            redact_next = True
    if not quiet:
        log("run: " + " ".join(shown))
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.stdout and not quiet:
        for line in proc.stdout.splitlines():
            log("  " + line)
    if check and proc.returncode != 0:
        fail(f"command failed ({proc.returncode}): {' '.join(shown)}")
    return proc


def have(cmd: str) -> bool:
    return shutil.which(cmd) is not None


def systemd_available() -> bool:
    return Path("/run/systemd/system").is_dir() and have("systemctl")


def active(unit: str) -> bool:
    if not systemd_available():
        return False
    rc = subprocess.run(
        ["systemctl", "is-active", "--quiet", unit],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    ).returncode
    return rc == 0


def enable_now(unit: str) -> None:
    run(["systemctl", "enable", "--now", unit])


def disable_now(unit: str) -> None:
    run(["systemctl", "disable", "--now", unit], check=False)


def read_env(path: Path = ENV_FILE) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip("'\"")
    except OSError:
        pass
    return values


def truthy(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def one_of(value: str, allowed: set[str], default: str) -> str:
    normalized = (value or "").strip().lower()
    return normalized if normalized in allowed else default


def wireless_interfaces() -> list[str]:
    try:
        names = sorted(p.name for p in Path("/sys/class/net").iterdir() if p.is_dir())
    except OSError:
        return []
    return [n for n in names if Path(f"/sys/class/net/{n}/wireless").exists()]


def default_route_interface() -> str:
    proc = subprocess.run(
        ["ip", "-o", "route", "show", "default"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    match = re.search(r"\bdev\s+(\S+)", proc.stdout or "")
    return match.group(1) if match else ""


def interface_ipv4(iface: str) -> list[str]:
    proc = subprocess.run(
        ["ip", "-o", "-4", "addr", "show", "dev", iface],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    return re.findall(r"\binet\s+(\d+\.\d+\.\d+\.\d+/\d+)", proc.stdout or "")


def _port_used_in(path: Path, port: int, proto: str) -> bool:
    try:
        lines = path.read_text(encoding="ascii").splitlines()[1:]
    except OSError:
        return False
    for line in lines:
        fields = line.split()
        if len(fields) < 4:
            continue
        state = fields[3]
        if proto == "tcp" and state != "0A":
            continue
        if proto == "udp" and state not in {"07", "0A"}:
            continue
        if fields[1].rpartition(":")[2].upper() == f"{port:04X}":
            return True
    return False


def port_used(port: int, proto: str = "tcp") -> bool:
    # A service can listen on IPv6 only.  Checking only /proc/net/tcp made the
    # portal install over an existing [::]:80 listener.
    return any(
        _port_used_in(Path(f"/proc/net/{name}"), port, proto)
        for name in (proto, proto + "6")
    )


def write_file(path: Path, content: str, mode: int = 0o644, owner: str = "root:root") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.chmod(tmp, mode)
    if owner:
        user, _, group = owner.partition(":")
        try:
            import pwd
            import grp

            os.chown(tmp, pwd.getpwnam(user).pw_uid, grp.getgrnam(group).gr_gid)
        except (KeyError, PermissionError, ImportError):
            pass
    os.replace(tmp, path)


def settings() -> dict[str, str]:
    env = read_env()
    wireless = wireless_interfaces()
    ap_iface = env.get("AP_WLAN_IFACE", "").strip() or (wireless[0] if wireless else "wlan0")
    uplink = env.get("AP_UPLINK_IFACE", "").strip() or default_route_interface()
    return {
        "ap_enabled": truthy(env.get("AP_ENABLED"), True),
        "backend": one_of(env.get("AP_NET_BACKEND", "auto"), {"auto", "networkmanager", "dhcpcd"}, "auto"),
        "security": one_of(env.get("AP_SECURITY", "open"), {"open", "wpa2"}, "open"),
        "ssid": env.get("AP_SSID", "LC-Hub").strip() or "LC-Hub",
        "address": env.get("AP_ADDRESS", "192.168.4.1").strip() or "192.168.4.1",
        "passphrase": env.get("AP_PASSPHRASE", ""),
        "channel": env.get("AP_CHANNEL", "6").strip() or "6",
        "country": env.get("AP_COUNTRY", "RU").strip().upper() or "RU",
        "nat": one_of(env.get("LC_AP_NAT", "auto"), {"auto", "yes", "no"}, "auto"),
        "portal": truthy(env.get("LC_CAPTIVE_PORTAL"), True),
        "dns_mode": one_of(env.get("LC_CAPTIVE_DNS", "wildcard"), {"wildcard", "probe", "off"}, "wildcard"),
        "portal_port": int(env.get("LCS_PORT", "18080") or "18080"),
        "ap_iface": ap_iface,
        "uplink": uplink,
        "env": env,
    }


def validate(cfg: dict[str, str]) -> None:
    try:
        address = ipaddress.IPv4Interface(f"{cfg['address']}/24")
    except ValueError as exc:
        fail(f"invalid AP address {cfg['address']!r}: {exc}")
    if address.ip in {address.network.network_address, address.network.broadcast_address}:
        fail("AP address must be a host address, not the /24 network or broadcast address")
    if not (1 <= int(cfg["portal_port"]) <= 65535):
        fail("portal port must be 1..65535")
    if len(cfg["ssid"].encode("utf-8")) > 32:
        fail("SSID must be at most 32 bytes")
    if "\n" in cfg["ssid"] or "\r" in cfg["ssid"]:
        fail("SSID must not contain line breaks")
    if cfg["security"] == "wpa2" and not (8 <= len(cfg["passphrase"]) <= 63):
        fail("WPA2 passphrase must be 8..63 characters")
    if "\n" in cfg["passphrase"] or "\r" in cfg["passphrase"]:
        fail("WPA2 passphrase must not contain line breaks")
    if len(cfg["country"]) != 2:
        fail("AP country must be a two-letter code")
    if cfg["channel"] not in {"auto", "1", "6", "11"}:
        fail("AP channel must be auto, 1, 6 or 11")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]+", cfg["ap_iface"]):
        fail(f"unsafe interface name: {cfg['ap_iface']!r}")
    if cfg["uplink"] and not re.fullmatch(r"[A-Za-z0-9_.:-]+", cfg["uplink"]):
        fail(f"unsafe uplink interface name: {cfg['uplink']!r}")
    wireless = wireless_interfaces()
    if cfg["ap_iface"] not in wireless:
        fail(f"wireless interface {cfg['ap_iface']!r} not found (found: {', '.join(wireless) or 'none'})")
    if cfg["uplink"] == cfg["ap_iface"]:
        fail("AP interface and uplink are the same; use Ethernet or a second Wi-Fi adapter")


def detect_backend(cfg: dict[str, str]) -> str:
    selected = cfg["backend"]
    nm = active("NetworkManager") and have("nmcli")
    dc = active("dhcpcd") and DHCPCD_CONF.exists()
    if selected == "networkmanager":
        if not nm:
            fail("NetworkManager selected, but it is not active or nmcli is missing")
        return "networkmanager"
    if selected == "dhcpcd":
        if not dc:
            fail("dhcpcd selected, but it is not active or /etc/dhcpcd.conf is missing")
        return "dhcpcd"
    if nm:
        return "networkmanager"
    if dc:
        return "dhcpcd"
    fail("neither NetworkManager nor dhcpcd is active; install one of them first")


def channel_value(cfg: dict[str, str]) -> int:
    return 6 if cfg["channel"] == "auto" else int(cfg["channel"])


def dhcp_range(address: str) -> tuple[str, str]:
    """Pick a .10-.254 range that never contains the AP address itself."""
    parts = address.split(".")
    base = ".".join(parts[:3])
    host = int(parts[3])
    start, end = 10, 254
    if start <= host <= end:
        if host - start <= end - host:
            start = host + 1
        else:
            end = host - 1
    return f"{base}.{start}", f"{base}.{end}"


def stop_legacy_units() -> None:
    # The old installer enabled the distribution hostapd/dnsmasq units and a
    # lc-network-boot helper that rewrites their configs at boot.  Our units
    # run the binaries with dedicated configs; leaving the legacy stack active
    # would fight for wlan and ports 53/67.
    for unit in (
        "hostapd.service",
        "hostapd@wlan1.service",
        "dnsmasq.service",
        "lc-network-boot.service",
        "lc-daily-restart.timer",
        "lc-daily-restart.service",
        "wlan0-ip.service",
        "lc-iptables-restore.service",
        "lc-backup.timer",
        "lc-backup.service",
    ):
        if active(unit):
            log(f"stopping legacy {unit} (replaced by dedicated lc-hub units)")
        run(["systemctl", "disable", "--now", unit], check=False, quiet=True)


def nm_profile_exists() -> bool:
    proc = subprocess.run(
        ["nmcli", "-t", "-f", "NAME", "connection", "show"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    return NM_CONNECTION in {line.strip() for line in (proc.stdout or "").splitlines()}


def clear_dhcpcd_backend() -> None:
    if not DHCPCD_CONF.exists() or not has_marker_block(DHCPCD_CONF):
        return
    replace_marker_block(DHCPCD_CONF, "")
    if active("dhcpcd"):
        log("removing the previous dhcpcd LC-HUB block and restarting dhcpcd")
        run(["systemctl", "restart", "dhcpcd"], check=False)


def clear_networkmanager_backend() -> None:
    if have("nmcli") and nm_profile_exists():
        log("removing the previous NetworkManager LC-HUB profile")
        run(["nmcli", "connection", "delete", NM_CONNECTION], check=False, quiet=True)


def clear_networkmanager_unmanaged(iface: str) -> None:
    """Remove a foreign unmanaged-devices rule for the AP interface.

    Some images and older installers mark wlan0 as unmanaged in
    /etc/NetworkManager/conf.d.  The NM profile can then never activate, and
    nmcli reports a misleading "no suitable device" error.  Back the file up
    before editing it and leave entries for other interfaces untouched.
    """
    if not NM_CONF_DIR.is_dir():
        return
    target = f"interface-name:{iface}"
    changed = False
    for path in sorted(NM_CONF_DIR.glob("*.conf")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if "unmanaged-devices" not in text:
            continue
        new_lines: list[str] = []
        file_changed = False
        for line in text.splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == "unmanaged-devices":
                entries = [item.strip() for item in value.split(",") if item.strip()]
                kept = [item for item in entries if item != target]
                if len(kept) != len(entries):
                    file_changed = True
                    if kept:
                        new_lines.append(f"{key}={','.join(kept)}")
                    continue
            new_lines.append(line)
        if not file_changed:
            continue
        backup_dir = HUB_DIR / "nm-backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup_dir / f"{path.name}.{int(time.time())}")
        if any(line.strip() and not line.strip().startswith("[") for line in new_lines):
            path.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")
        else:
            path.unlink()
        changed = True
    if changed:
        log(f"removed a foreign NetworkManager unmanaged-devices rule for {iface}")
        run(["systemctl", "restart", "NetworkManager"], check=False)
        time.sleep(2)


def apply_networkmanager(cfg: dict[str, str]) -> None:
    if not have("nmcli"):
        fail("nmcli is required for the NetworkManager backend")
    clear_networkmanager_unmanaged(cfg["ap_iface"])
    clear_dhcpcd_backend()
    if nm_profile_exists():
        run(["nmcli", "connection", "delete", NM_CONNECTION], check=False, quiet=True)
    run(
        [
            "nmcli",
            "connection",
            "add",
            "type",
            "wifi",
            "ifname",
            cfg["ap_iface"],
            "con-name",
            NM_CONNECTION,
            "autoconnect",
            "yes",
            "ssid",
            cfg["ssid"],
        ]
    )
    run(
        [
            "nmcli",
            "connection",
            "modify",
            NM_CONNECTION,
            "connection.interface-name",
            cfg["ap_iface"],
            "connection.autoconnect-priority",
            "100",
            "802-11-wireless.mode",
            "ap",
            "802-11-wireless.band",
            "bg",
            "802-11-wireless.channel",
            str(channel_value(cfg)),
            "ipv4.method",
            "manual",
            "ipv4.addresses",
            f"{cfg['address']}/24",
            "ipv4.never-default",
            "yes",
            "ipv6.method",
            "ignore",
        ]
    )
    if cfg["security"] == "wpa2":
        run(
            [
                "nmcli",
                "connection",
                "modify",
                NM_CONNECTION,
                "wifi-sec.key-mgmt",
                "wpa-psk",
                "wifi-sec.psk",
                cfg["passphrase"],
                "wifi-sec.proto",
                "rsn",
                "wifi-sec.pairwise",
                "ccmp",
                "wifi-sec.group",
                "ccmp",
            ]
        )
    # A freshly created profile has no wifi-security section for an open AP.
    # Setting wifi-sec.key-mgmt=none makes nmcli emit a WEP warning and can
    # produce a profile that NetworkManager refuses to activate.
    run(["nmcli", "connection", "up", NM_CONNECTION])
    for _ in range(20):
        if interface_ipv4(cfg["ap_iface"]):
            break
        time.sleep(0.5)
    if not interface_ipv4(cfg["ap_iface"]):
        fail(f"{cfg['ap_iface']} did not get {cfg['address']}/24")


def has_marker_block(path: Path) -> bool:
    try:
        return MARK_BEGIN in path.read_text(encoding="utf-8")
    except OSError:
        return False


def replace_marker_block(path: Path, content: str) -> bool:
    try:
        original = path.read_text(encoding="utf-8")
    except OSError:
        original = ""
    had_marker = MARK_BEGIN in original
    lines = []
    skip = False
    for line in original.splitlines():
        if line.strip() == MARK_BEGIN:
            skip = True
            continue
        if line.strip() == MARK_END:
            skip = False
            continue
        if not skip:
            lines.append(line)
    base = "\n".join(lines).rstrip()
    if content.strip():
        text = (base + "\n\n" if base else "") + content.strip() + "\n"
    else:
        text = (base + "\n") if base else ""
    write_file(path, text, 0o644)
    return had_marker


def apply_dhcpcd(cfg: dict[str, str]) -> None:
    if not DHCPCD_CONF.exists():
        fail("/etc/dhcpcd.conf is missing")
    clear_networkmanager_backend()
    # hostapd owns the interface; a station-mode wpa_supplicant on the same
    # wlan would make hostapd fail with "interface busy".
    for unit in (f"wpa_supplicant@{cfg['ap_iface']}.service", "wpa_supplicant.service"):
        if active(unit):
            log(f"stopping {unit} before hostapd")
            run(["systemctl", "stop", unit], check=False)
    replace_marker_block(
        DHCPCD_CONF,
        f"""{MARK_BEGIN}
interface {cfg['ap_iface']}
static ip_address={cfg['address']}/24
nohook wpa_supplicant
{MARK_END}""",
    )
    run(["systemctl", "restart", "dhcpcd"], timeout=60)
    for _ in range(20):
        if interface_ipv4(cfg["ap_iface"]):
            break
        time.sleep(0.5)
    if not interface_ipv4(cfg["ap_iface"]):
        fail(f"{cfg['ap_iface']} did not get {cfg['address']}/24 from dhcpcd")
    # The distribution hostapd service is not used; our dedicated unit starts
    # the binary with /etc/lc-hub/hostapd.conf.
    if active("hostapd.service"):
        run(["systemctl", "disable", "--now", "hostapd.service"], check=False)
    write_hostapd(cfg)


def write_hostapd(cfg: dict[str, str]) -> None:
    lines = [
        f"interface={cfg['ap_iface']}",
        "driver=nl80211",
        f"ssid={cfg['ssid']}",
        "hw_mode=g",
        f"channel={channel_value(cfg)}",
        f"country_code={cfg['country']}",
        "ieee80211d=1",
        "wmm_enabled=1",
        "auth_algs=1",
        "ignore_broadcast_ssid=0",
        "ctrl_interface=/run/lc-hub/hostapd",
    ]
    if cfg["security"] == "wpa2":
        lines.extend(
            [
                "wpa=2",
                "wpa_key_mgmt=WPA-PSK",
                "wpa_pairwise=CCMP",
                "rsn_pairwise=CCMP",
                f"wpa_passphrase={cfg['passphrase']}",
            ]
        )
    write_file(HOSTAPD_CONF, "\n".join(lines) + "\n", 0o600)


def write_dnsmasq(cfg: dict[str, str]) -> None:
    dhcp_start, dhcp_end = dhcp_range(cfg["address"])
    lines = [
        f"interface={cfg['ap_iface']}",
        "bind-interfaces",
        "dhcp-authoritative",
        f"dhcp-range={dhcp_start},{dhcp_end},255.255.255.0,24h",
        f"dhcp-option=3,{cfg['address']}",
        f"dhcp-option=6,{cfg['address']}",
        "domain-needed",
        "bogus-priv",
        "dhcp-leasefile=/run/lc-hub/dnsmasq.leases",
    ]
    if cfg["dns_mode"] == "wildcard":
        lines.extend([f"address=/#/{cfg['address']}", f"address=/chat.local/{cfg['address']}"])
    elif cfg["dns_mode"] == "probe":
        for domain in (
            "connectivitycheck.gstatic.com",
            "clients3.google.com",
            "connectivitycheck.android.com",
            "captive.apple.com",
            "www.apple.com",
            "msftconnecttest.com",
            "www.msftconnecttest.com",
            "msftncsi.com",
        ):
            lines.append(f"address=/{domain}/{cfg['address']}")
        lines.append(f"address=/chat.local/{cfg['address']}")
    else:
        lines.append(f"address=/chat.local/{cfg['address']}")
    write_file(DNSMASQ_CONF, "\n".join(lines) + "\n", 0o644)


def firewall_conflict() -> str:
    if have("ufw"):
        proc = subprocess.run(
            ["ufw", "status"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        if "Status: active" in (proc.stdout or ""):
            return "ufw"
    if active("firewalld"):
        return "firewalld"
    if active("docker"):
        return "docker"
    return ""


def nat_enabled(cfg: dict[str, str]) -> bool:
    if cfg["nat"] == "no":
        return False
    if not cfg["uplink"]:
        if cfg["nat"] == "yes":
            fail("LC_AP_NAT=yes but no default-route interface was found")
        log("no uplink/default route: NAT disabled")
        return False
    conflict = firewall_conflict()
    if conflict:
        if cfg["nat"] == "yes":
            fail(
                f"LC_AP_NAT=yes, but {conflict} is active. "
                "Configure forwarding there or set LC_AP_NAT=no/auto."
            )
        log(f"{conflict} is active: NAT disabled to avoid fighting its rules")
        return False
    return True


def firewall_state() -> dict[str, str]:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("interface") and data.get("uplink"):
            return {
                "ap_iface": str(data["interface"]),
                "uplink": str(data["uplink"]),
            }
    except (OSError, json.JSONDecodeError):
        pass
    cfg = settings()
    return {"ap_iface": cfg["ap_iface"], "uplink": cfg["uplink"]}


def firewall_apply(cfg: dict[str, str] | None = None) -> None:
    cfg = cfg or settings()
    if not nat_enabled(cfg):
        firewall_remove()
        return
    # Remove any old rules from both nftables and iptables before installing
    # the new family.  Otherwise a previous nft/iptables switch leaves stale
    # NAT/FORWARD rules.
    firewall_remove()
    run(["sysctl", "-w", "net.ipv4.ip_forward=1"], check=False)
    write_file(
        Path("/etc/sysctl.d/99-lc-hub.conf"),
        "net.ipv4.ip_forward=1\n",
        0o644,
    )
    if have("nft"):
        subnet = f"{cfg['address'].rsplit('.', 1)[0]}.0/24"
        rules = f"""table inet lc_hub {{
    chain forward {{
        type filter hook forward priority 0; policy accept;
        iifname "{cfg['ap_iface']}" accept
        oifname "{cfg['ap_iface']}" ct state established,related accept
    }}
    chain postrouting {{
        type nat hook postrouting priority 100; policy accept;
        ip saddr {subnet} oifname "{cfg['uplink']}" masquerade
    }}
}}
"""
        rules_path = HUB_DIR / "firewall.nft"
        write_file(rules_path, rules, 0o600)
        run(["nft", "delete", "table", "inet", "lc_hub"], check=False, quiet=True)
        run(["nft", "-f", str(rules_path)])
    else:
        # Keep a single idempotent rule set with comments.  It is re-applied by
        # the unit on every boot; no iptables-persistent involvement.
        run(["iptables", "-t", "nat", "-D", "POSTROUTING", "-o", cfg["uplink"], "-m", "comment", "--comment", "LC-HUB", "-j", "MASQUERADE"], check=False)
        run(["iptables", "-D", "FORWARD", "-i", cfg["ap_iface"], "-m", "comment", "--comment", "LC-HUB", "-j", "ACCEPT"], check=False)
        run(["iptables", "-D", "FORWARD", "-o", cfg["ap_iface"], "-m", "state", "--state", "RELATED,ESTABLISHED", "-m", "comment", "--comment", "LC-HUB", "-j", "ACCEPT"], check=False)
        run(["iptables", "-t", "nat", "-A", "POSTROUTING", "-o", cfg["uplink"], "-m", "comment", "--comment", "LC-HUB", "-j", "MASQUERADE"])
        run(["iptables", "-A", "FORWARD", "-i", cfg["ap_iface"], "-m", "comment", "--comment", "LC-HUB", "-j", "ACCEPT"])
        run(["iptables", "-A", "FORWARD", "-o", cfg["ap_iface"], "-m", "state", "--state", "RELATED,ESTABLISHED", "-m", "comment", "--comment", "LC-HUB", "-j", "ACCEPT"])


def firewall_remove() -> None:
    if have("nft"):
        run(["nft", "delete", "table", "inet", "lc_hub"], check=False, quiet=True)
    if have("iptables"):
        applied = firewall_state()
        if applied["uplink"]:
            run(["iptables", "-t", "nat", "-D", "POSTROUTING", "-o", applied["uplink"], "-m", "comment", "--comment", "LC-HUB", "-j", "MASQUERADE"], check=False)
        if applied["ap_iface"]:
            run(["iptables", "-D", "FORWARD", "-i", applied["ap_iface"], "-m", "comment", "--comment", "LC-HUB", "-j", "ACCEPT"], check=False)
            run(["iptables", "-D", "FORWARD", "-o", applied["ap_iface"], "-m", "state", "--state", "RELATED,ESTABLISHED", "-m", "comment", "--comment", "LC-HUB", "-j", "ACCEPT"], check=False)
    (HUB_DIR / "firewall.nft").unlink(missing_ok=True)
    Path("/etc/sysctl.d/99-lc-hub.conf").unlink(missing_ok=True)


def write_captive_env(cfg: dict[str, str]) -> None:
    content = (
        f"LC_PORTAL_URL=http://{cfg['address']}:{cfg['portal_port']}/\n"
        f"LC_CAPTIVE_BIND={cfg['address']}\n"
        "LC_CAPTIVE_PORT=80\n"
    )
    write_file(APP_ROOT / "config" / "captive.env", content, 0o644)


def enable_portal(cfg: dict[str, str]) -> None:
    if not cfg["portal"]:
        disable_now(PORTAL_UNIT)
        return
    if port_used(80, "tcp") and not active(PORTAL_UNIT):
        fail("TCP port 80 is already in use by another service; captive portal cannot start")
    write_captive_env(cfg)
    enable_now(PORTAL_UNIT)
    run(["systemctl", "restart", PORTAL_UNIT], check=False)
    if not active(PORTAL_UNIT):
        fail("captive portal did not start; check: journalctl -u lc-captive-portal -n 50")


def enable_units(cfg: dict[str, str], backend: str) -> None:
    if not systemd_available():
        fail("systemd is required to manage the access point")
    run(["systemctl", "daemon-reload"], check=False)

    def reconcile(unit: str, enabled: bool) -> None:
        if not enabled:
            disable_now(unit)
            return
        enable_now(unit)
        # enable --now does nothing to an already active unit; restart it so
        # changed dnsmasq/hostapd/firewall config is actually loaded.
        run(["systemctl", "restart", unit], check=False)

    reconcile(DNSMASQ_UNIT, True)
    reconcile(HOSTAPD_UNIT, backend == "dhcpcd")
    reconcile(FIREWALL_UNIT, nat_enabled(cfg))
    for unit, enabled in (
        (DNSMASQ_UNIT, True),
        (HOSTAPD_UNIT, backend == "dhcpcd"),
        (FIREWALL_UNIT, nat_enabled(cfg)),
    ):
        if enabled and not active(unit):
            fail(f"{unit} did not become active; check: journalctl -u {unit} -n 50")
    enable_portal(cfg)


def apply() -> None:
    if os.geteuid() != 0:
        fail("root required: sudo lc network apply")
    cfg = settings()
    if not cfg["ap_enabled"]:
        log("AP disabled in app.env")
        remove()
        return
    validate(cfg)
    backend = detect_backend(cfg)
    stop_legacy_units()
    write_file(
        NETWORK_ENV,
        "\n".join(
            [
                f"LC_NET_BACKEND={backend}",
                f"LC_AP_IFACE={cfg['ap_iface']}",
                f"LC_AP_UPLINK={cfg['uplink']}",
                f"LC_AP_ADDRESS={cfg['address']}",
                f"LC_AP_NAT={'yes' if nat_enabled(cfg) else 'no'}",
                "",
            ]
        ),
        0o644,
    )
    if backend == "networkmanager":
        apply_networkmanager(cfg)
    else:
        apply_dhcpcd(cfg)
    write_dnsmasq(cfg)
    firewall_apply(cfg)
    enable_units(cfg, backend)
    write_file(
        STATE_FILE,
        json.dumps(
            {
                "backend": backend,
                "interface": cfg["ap_iface"],
                "uplink": cfg["uplink"],
                "address": cfg["address"],
                "ssid": cfg["ssid"],
                "security": cfg["security"],
                "channel": channel_value(cfg),
                "nat": nat_enabled(cfg),
                "dns_mode": cfg["dns_mode"],
            },
            indent=2,
        )
        + "\n",
        0o644,
    )
    log(f"AP ready: {cfg['ssid']} {cfg['address']}/24 on {cfg['ap_iface']} ({backend})")


def remove() -> None:
    if os.geteuid() != 0:
        fail("root required: sudo lc network remove")
    cfg = settings()
    disable_now(PORTAL_UNIT)
    disable_now(DNSMASQ_UNIT)
    disable_now(HOSTAPD_UNIT)
    disable_now(FIREWALL_UNIT)
    firewall_remove()
    clear_networkmanager_backend()
    if DHCPCD_CONF.exists() and has_marker_block(DHCPCD_CONF):
        replace_marker_block(DHCPCD_CONF, "")
        if active("dhcpcd"):
            run(["systemctl", "restart", "dhcpcd"], check=False)
    for path in (DNSMASQ_CONF, HOSTAPD_CONF, NETWORK_ENV, STATE_FILE, APP_ROOT / "config" / "captive.env"):
        path.unlink(missing_ok=True)
    try:
        HUB_DIR.rmdir()
    except OSError:
        pass
    log("AP/captive network removed")


def status(as_json: bool = False) -> None:
    cfg = settings()
    backend = cfg["backend"]
    if backend == "auto":
        backend = "networkmanager" if active("NetworkManager") and have("nmcli") else (
            "dhcpcd" if active("dhcpcd") else "unknown"
        )
    data = {
        "configured_backend": cfg["backend"],
        "active_backend": backend,
        "ap_enabled": cfg["ap_enabled"],
        "interface": cfg["ap_iface"],
        "uplink": cfg["uplink"],
        "address": cfg["address"],
        "ssid": cfg["ssid"],
        "security": cfg["security"],
        "ipv4": interface_ipv4(cfg["ap_iface"]),
        "dnsmasq": active(DNSMASQ_UNIT),
        "hostapd": active(HOSTAPD_UNIT),
        "firewall": active(FIREWALL_UNIT),
        "portal": active(PORTAL_UNIT),
        "nm_profile": nm_profile_exists() if have("nmcli") else False,
    }
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return
    print("LC network")
    for key, value in data.items():
        print(f"  {key}: {value}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LC access-point manager")
    parser.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=["apply", "remove", "status", "firewall-apply", "firewall-remove"],
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.action == "apply":
        apply()
    elif args.action == "remove":
        remove()
    elif args.action == "status":
        status(args.json)
    elif args.action == "firewall-apply":
        if os.geteuid() != 0:
            fail("root required")
        firewall_apply()
    elif args.action == "firewall-remove":
        if os.geteuid() != 0:
            fail("root required")
        firewall_remove()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
