#!/usr/bin/env python3
"""Read-only preflight / doctor for the Local Chat Server installer.

The installer must not start changing /etc, systemd or the running server
before it knows that the target can actually host the requested setup.  This
script only reads: it never installs packages, starts services or writes files.

Usage:
    sudo python3 lc_preflight.py --mode install
    sudo python3 lc_preflight.py --mode update --json
    sudo lc doctor

Exit codes:
    0  no failures (warnings are allowed)
    1  at least one failure, or --strict with warnings
    2  internal/usage error
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

APP_ROOT = Path(os.environ.get("APP_ROOT", "/opt/local-chat-server"))
ENV_FILE = APP_ROOT / "config" / "app.env"
CHECKS: list[dict[str, str]] = []


def add(name: str, level: str, message: str, fix: str = "") -> None:
    CHECKS.append(
        {"name": name, "level": level, "message": message, "fix": fix}
    )


def run(cmd: list[str], timeout: float = 4.0) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, (proc.stdout or "").strip()
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def have(cmd: str) -> bool:
    return shutil.which(cmd) is not None


def systemd_available() -> bool:
    return Path("/run/systemd/system").is_dir()


def systemd_active(name: str) -> bool:
    if not systemd_available() or not have("systemctl"):
        return False
    rc, out = run(["systemctl", "is-active", name], timeout=2)
    return rc == 0 and out.splitlines() and out.splitlines()[0].strip() == "active"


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


def env_bool(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def os_release() -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        for raw in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if "=" not in raw:
                continue
            key, _, value = raw.partition("=")
            values[key] = value.strip().strip('"')
    except OSError:
        pass
    return values


def command_output(cmd: list[str], timeout: float = 3.0) -> str:
    rc, out = run(cmd, timeout=timeout)
    return out if rc == 0 else ""


def interfaces() -> list[str]:
    try:
        return sorted(
            p.name for p in Path("/sys/class/net").iterdir() if p.is_dir()
        )
    except OSError:
        return []


def wireless_interfaces() -> list[str]:
    result = []
    for name in interfaces():
        if Path(f"/sys/class/net/{name}/wireless").exists():
            result.append(name)
    return result


def default_route_interface() -> str:
    out = command_output(["ip", "-o", "route", "show", "default"])
    match = re.search(r"\bdev\s+(\S+)", out)
    return match.group(1) if match else ""


def listen_entries() -> list[tuple[str, int, str]]:
    """Return (proto, port, local_address) for listening sockets."""
    entries: list[tuple[str, int, str]] = []
    for proto, path in (
        ("tcp", "/proc/net/tcp"),
        ("tcp6", "/proc/net/tcp6"),
        ("udp", "/proc/net/udp"),
        ("udp6", "/proc/net/udp6"),
    ):
        try:
            lines = Path(path).read_text(encoding="ascii").splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) < 4:
                continue
            # tcp: st is 0A (LISTEN); udp: 07 (UNCONN).
            state = fields[3]
            if proto.startswith("tcp") and state != "0A":
                continue
            if proto.startswith("udp") and state not in {"07", "0A"}:
                continue
            local = fields[1]
            if ":" not in local:
                continue
            address, _, port_hex = local.rpartition(":")
            try:
                port = int(port_hex, 16)
            except ValueError:
                continue
            if port == 0:
                continue
            entries.append((proto, port, address))
    return entries


def port_owner(port: int, proto: str = "tcp") -> str:
    if not have("ss"):
        return ""
    flag = "-lunp" if proto.startswith("udp") else "-ltnp"
    out = command_output(["ss", flag], timeout=3)
    for line in out.splitlines():
        if f":{port} " not in line and not line.rstrip().endswith(f":{port}"):
            continue
        match = re.search(r'users:\(\("([^"]+)"', line)
        if match:
            return match.group(1)
    return ""


def port_in_use(port: int, proto: str = "tcp") -> bool:
    return any(p == port and pr.startswith(proto) for pr, p, _ in listen_entries())


def port_pids(port: int, proto: str = "tcp") -> list[int]:
    if not have("ss"):
        return []
    flag = "-lunp" if proto.startswith("udp") else "-ltnp"
    out = command_output(["ss", flag], timeout=3)
    pids: list[int] = []
    for line in out.splitlines():
        if f":{port} " not in line and not line.rstrip().endswith(f":{port}"):
            continue
        match = re.search(r"pid=(\d+)", line)
        if match:
            pids.append(int(match.group(1)))
    return pids


def process_belongs_to_app(pid: int) -> bool:
    try:
        exe = Path(f"/proc/{pid}/exe").resolve()
        if str(APP_ROOT) in str(exe):
            return True
    except OSError:
        pass
    try:
        cgroup = Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8", errors="replace")
        if any(
            name in cgroup
            for name in (
                "local-chat-server.service",
                "lc-captive-portal.service",
                "lc-hub-dnsmasq.service",
                "lc-hub-hostapd.service",
            )
        ):
            return True
    except OSError:
        pass
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(
            "utf-8", errors="replace"
        )
        return str(APP_ROOT) in cmdline
    except OSError:
        return False


def port_is_ours(port: int, proto: str = "tcp") -> bool:
    return any(process_belongs_to_app(pid) for pid in port_pids(port, proto))


def contain(port: int, proto: str = "tcp") -> str:
    if not port_in_use(port, proto):
        return ""
    owner = port_owner(port, proto)
    return owner or "unknown process"


def database_path(settings: dict[str, str]) -> Path:
    raw = settings.get("LCS_DATABASE_URL", "sqlite:///data/sqlite/local_chat.db")
    if raw.startswith("sqlite:///"):
        raw = raw[len("sqlite:///") :].split("?", 1)[0]
    path = Path(raw)
    if not path.is_absolute():
        path = (APP_ROOT / path).resolve()
    return path


def check_platform() -> None:
    release = os_release()
    os_id = release.get("ID", "")
    version = release.get("VERSION_ID", "")
    if os_id in {"debian", "raspbian", "ubuntu"}:
        add("os", "ok", f"{release.get('PRETTY_NAME', os_id)}")
    else:
        add(
            "os",
            "fail",
            f"unsupported OS: {release.get('PRETTY_NAME', 'unknown')}",
            "Use Raspberry Pi OS / Debian 12+ (64-bit).",
        )
    if version:
        try:
            major = int(version.split(".")[0])
        except ValueError:
            major = 0
        if major and major < 12:
            add(
                "os-version",
                "fail",
                f"Debian/Raspberry Pi OS {version} is too old",
                "Upgrade to Bookworm (Debian 12) or newer.",
            )
        else:
            add("os-version", "ok", f"Debian/Raspberry Pi OS {version}")
    arch = platform.machine()
    if arch in {"aarch64", "arm64"}:
        add("arch", "ok", "ARM 64-bit")
    elif arch in {"x86_64", "AMD64"}:
        add("arch", "warn", "x86_64 is a test/virtual environment, not a Pi")
    else:
        add("arch", "fail", f"unsupported architecture: {arch}")


def check_python() -> None:
    if sys.version_info >= (3, 10):
        add("python", "ok", platform.python_version())
    else:
        add(
            "python",
            "fail",
            f"Python {platform.python_version()} is too old",
            "Install Python 3.10+ (Bookworm or newer).",
        )


def check_disk() -> None:
    target = APP_ROOT if APP_ROOT.exists() else Path("/")
    try:
        usage = shutil.disk_usage(str(target))
    except OSError as exc:
        add("disk", "warn", f"cannot inspect disk space: {exc}")
        return
    free_mb = usage.free // (1024 * 1024)
    if free_mb < 700:
        add(
            "disk",
            "fail",
            f"only {free_mb} MB free on {target}",
            "Free at least ~700 MB for code, venv, database and backups.",
        )
    elif free_mb < 1500:
        add("disk", "warn", f"{free_mb} MB free — tight for media and backups")
    else:
        add("disk", "ok", f"{free_mb} MB free")


def check_apt() -> None:
    if have("apt-get"):
        add("apt", "ok", "apt-get available")
    else:
        add("apt", "fail", "apt-get not found", "This installer currently targets Debian-based systems.")
    if systemd_available():
        add("systemd", "ok", "systemd is running")
    else:
        add("systemd", "fail", "systemd is not running", "Boot the target with systemd.")


def check_network_managers(settings: dict[str, str]) -> None:
    nm = systemd_active("NetworkManager")
    dc = systemd_active("dhcpcd")
    nm_cli = have("nmcli")
    selected = settings.get("LC_NET_BACKEND", "auto").strip().lower()
    if nm:
        add("netmanager", "ok", "NetworkManager is active")
    else:
        add("netmanager", "info", "NetworkManager is not active")
    if dc:
        add("dhcpcd", "ok", "dhcpcd is active")
    else:
        add("dhcpcd", "info", "dhcpcd is not active")
    if nm and dc:
        add(
            "netmanager-conflict",
            "warn",
            "both NetworkManager and dhcpcd are active",
            "Choose LC_NET_BACKEND explicitly; do not let both manage wlan0.",
        )
    if selected == "networkmanager":
        if not nm or not nm_cli:
            add(
                "netmanager-selected",
                "fail",
                "LC_NET_BACKEND=networkmanager but NetworkManager/nmcli is missing",
                "Install/start NetworkManager or use LC_NET_BACKEND=auto.",
            )
        else:
            add("netmanager-selected", "ok", "NetworkManager backend selected")
    elif selected == "dhcpcd":
        if not dc:
            add(
                "dhcpcd-selected",
                "fail",
                "LC_NET_BACKEND=dhcpcd but dhcpcd is not active",
                "Start dhcpcd or use LC_NET_BACKEND=auto.",
            )
        elif not Path("/etc/dhcpcd.conf").exists():
            add(
                "dhcpcd-config",
                "fail",
                "/etc/dhcpcd.conf is missing",
                "Reinstall dhcpcd or use LC_NET_BACKEND=networkmanager.",
            )
        else:
            add("dhcpcd-selected", "ok", "dhcpcd backend selected")
    elif selected not in {"", "auto"}:
        add(
            "netmanager-selected",
            "fail",
            f"unknown LC_NET_BACKEND={selected}",
            "Use auto, networkmanager or dhcpcd.",
        )


def check_interfaces(settings: dict[str, str]) -> None:
    ifaces = interfaces()
    wireless = wireless_interfaces()
    add("interfaces", "info", "interfaces: " + (", ".join(ifaces) or "none"))
    if not wireless:
        add(
            "wifi-interface",
            "fail" if env_bool(settings.get("AP_ENABLED"), True) else "warn",
            "no wireless interface found",
            "Use a Wi-Fi adapter or disable the AP.",
        )
        return
    ap_iface = settings.get("AP_WLAN_IFACE", "").strip() or wireless[0]
    if ap_iface not in wireless:
        add(
            "wifi-interface",
            "fail",
            f"AP interface {ap_iface} is not a wireless interface",
            "Choose one of: " + ", ".join(wireless),
        )
    else:
        add("wifi-interface", "ok", f"AP interface: {ap_iface}")
    uplink = settings.get("AP_UPLINK_IFACE", "").strip() or default_route_interface()
    if uplink:
        add("uplink", "ok", f"uplink/default route: {uplink}")
    else:
        add(
            "uplink",
            "info",
            "no default route found; AP clients will reach the portal but not the internet",
            "Connect Ethernet/Wi-Fi uplink if internet access is required.",
        )


def check_ports(settings: dict[str, str], mode: str) -> None:
    portal_port = int(settings.get("LCS_PORT", "18080") or "18080")
    portal_enabled = env_bool(settings.get("LC_CAPTIVE_PORTAL"), True)
    ap_enabled = env_bool(settings.get("AP_ENABLED"), True)
    for port, proto, label, required in (
        (portal_port, "tcp", "portal", True),
        (80, "tcp", "captive portal", portal_enabled and ap_enabled),
        (53, "udp", "DNS", ap_enabled),
        (67, "udp", "DHCP", ap_enabled),
    ):
        if not required:
            continue
        owner = contain(port, proto)
        if not owner:
            add(f"port-{port}", "ok", f"{label}: free")
            continue
        # Process names are not proof of ownership: another python3/dnsmasq
        # can occupy the port.  Check the executable or systemd cgroup.  The
        # same ownership rule applies to `lc doctor`, otherwise a healthy
        # running install reports its own ports as four hard failures.
        ours = port_is_ours(port, proto)
        if ours:
            add(f"port-{port}", "info", f"{label}: owned by {owner} (existing install)")
        else:
            add(
                f"port-{port}",
                "fail",
                f"{label}: {proto} port {port} is used by {owner}",
                "Stop the other service or choose a different setup.",
            )


def check_services() -> None:
    for service, level in (
        ("nginx", "warn"),
        ("apache2", "warn"),
        ("dnsmasq", "warn"),
        ("systemd-resolved", "info"),
        ("hostapd", "info"),
        ("firewalld", "warn"),
        ("ufw", "warn"),
        ("docker", "warn"),
    ):
        if systemd_active(service):
            add(f"service-{service}", level, f"{service} is active")
    if have("ufw"):
        rc, out = run(["ufw", "status"], timeout=2)
        if rc == 0 and "Status: active" in out:
            add(
                "firewall-ufw",
                "warn",
                "ufw is active; NAT/forward rules may need explicit allowance",
            )
    if have("firewall-cmd"):
        rc, out = run(["firewall-cmd", "--state"], timeout=2)
        if rc == 0 and out.strip() == "running":
            add(
                "firewall-firewalld",
                "warn",
                "firewalld is active; NAT/forward rules may need explicit allowance",
            )


def check_install(settings: dict[str, str], mode: str) -> None:
    channel = settings.get("LC_INSTALL_CHANNEL", "").strip().lower()
    if not ENV_FILE.exists():
        add("install", "info", "no existing install found")
        return
    add("install", "info", f"existing install: {APP_ROOT}")
    if channel and channel != "curl":
        add(
            "install-channel",
            "fail" if mode == "install" else "info",
            f"existing install channel is {channel}",
            "Use apt/dnf/pacman for this installation, or remove it before a curl install.",
        )
    elif channel == "curl":
        add("install-channel", "ok", "existing curl install")
    else:
        add("install-channel", "info", "install channel is not recorded (assume curl)")
    version_file = APP_ROOT / "app" / "version.py"
    if version_file.exists():
        match = re.search(
            r'^__version__\s*=\s*"([^"]+)"',
            version_file.read_text(encoding="utf-8", errors="replace"),
            re.M,
        )
        if match:
            add("version", "info", f"installed version: {match.group(1)}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_manifest() -> None:
    manifest_path = APP_ROOT / "manifest.json"
    if not manifest_path.exists():
        level = "warn" if ENV_FILE.exists() else "info"
        add(
            "manifest",
            level,
            "manifest.json is missing; installed UI hashes cannot be verified",
            "Re-run the installer or rebuild the release manifest.",
        )
        return
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        add("manifest", "fail", f"cannot read manifest.json: {exc}")
        return
    version_file = APP_ROOT / "app" / "version.py"
    if version_file.exists():
        match = re.search(
            r'^__version__\s*=\s*"([^"]+)"',
            version_file.read_text(encoding="utf-8", errors="replace"),
            re.M,
        )
        if match and manifest.get("server_version") not in {None, "", match.group(1)}:
            add(
                "manifest-version",
                "fail",
                f"manifest version {manifest.get('server_version')} != installed {match.group(1)}",
            )
        elif match:
            add("manifest-version", "ok", f"server {match.group(1)}")
    ui = manifest.get("ui") or {}
    if not isinstance(ui, dict) or not ui:
        add("manifest-ui", "warn", "manifest has no UI hashes")
        return
    bad = []
    for relative, info in ui.items():
        if not isinstance(info, dict) or "sha256" not in info:
            bad.append(f"{relative}: malformed entry")
            continue
        if relative.startswith("/") or ".." in Path(relative).parts:
            bad.append(f"{relative}: unsafe path")
            continue
        file_path = APP_ROOT / relative
        if not file_path.is_file():
            bad.append(f"{relative}: missing")
            continue
        actual = sha256_file(file_path)
        if actual != info["sha256"]:
            bad.append(f"{relative}: hash mismatch")
    if bad:
        add(
            "manifest-ui",
            "fail",
            "UI verification failed: " + "; ".join(bad),
            "Reinstall the matching release; do not mix app.js/admin.html from different builds.",
        )
    else:
        add("manifest-ui", "ok", f"{len(ui)} UI files match the manifest")


def check_database(settings: dict[str, str]) -> None:
    db = database_path(settings)
    if not db.exists():
        add("database", "info", f"database will be created at {db}")
        return
    if not os.access(db, os.R_OK):
        add("database", "fail", f"cannot read database: {db}")
        return
    try:
        import sqlite3

        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
        try:
            row = connection.execute(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
            ).fetchone()
            count = 0
            if row and row[0]:
                count = connection.execute(
                    "SELECT count(*) FROM schema_migrations"
                ).fetchone()[0]
            add("database", "ok", f"{db} ({count} migrations)")
        finally:
            connection.close()
    except Exception as exc:
        add("database", "warn", f"cannot inspect {db}: {exc}")


def check_clock() -> None:
    year = datetime.now().year
    if 2024 <= year <= 2033:
        add("clock", "ok", datetime.now().strftime("%Y-%m-%d %H:%M"))
    else:
        add(
            "clock",
            "fail",
            f"system clock looks wrong: {datetime.now():%Y-%m-%d %H:%M}",
            "Set NTP or the date before HTTPS downloads.",
        )
    if have("timedatectl"):
        rc, out = run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], timeout=2)
        if rc == 0:
            add("ntp", "ok" if out.strip().lower() == "yes" else "warn", f"NTP synchronized: {out.strip() or 'unknown'}")


def check_network_access(settings: dict[str, str]) -> None:
    for host in ("github.com", "pypi.org"):
        try:
            with socket.create_connection((host, 443), timeout=3):
                add(f"net-{host}", "ok", f"{host}:443 reachable")
        except OSError:
            add(
                f"net-{host}",
                "warn",
                f"{host}:443 is not reachable",
                "Use an offline tarball with wheels, or fix DNS/internet before installing.",
            )
    if have("getent"):
        rc, out = run(["getent", "hosts", "chat.local"], timeout=2)
        if rc == 0 and out:
            add("chat-local", "ok", out.splitlines()[0])
        else:
            add(
                "chat-local",
                "info",
                "chat.local does not resolve yet",
                "The AP DNS/mDNS setup will provide it after the network phase.",
            )
    hostname = command_output(["hostname"], timeout=1)
    if hostname:
        add("hostname", "info", hostname)


def build_report(mode: str, strict: bool) -> dict:
    failures = sum(1 for c in CHECKS if c["level"] == "fail")
    warnings = sum(1 for c in CHECKS if c["level"] == "warn")
    return {
        "tool": "lc_preflight",
        "mode": mode,
        "app_root": str(APP_ROOT),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "ok": sum(1 for c in CHECKS if c["level"] == "ok"),
            "warnings": warnings,
            "failures": failures,
            "checks": len(CHECKS),
        },
        "strict": strict,
        "checks": CHECKS,
    }


def print_human(report: dict) -> None:
    print(f"LC preflight ({report['mode']}): {report['app_root']}")
    for check in report["checks"]:
        level = check["level"].upper()
        print(f"  [{level:<4}] {check['name']}: {check['message']}")
        if check.get("fix"):
            print(f"           fix: {check['fix']}")
    summary = report["summary"]
    print(
        f"Summary: {summary['ok']} ok, {summary['warnings']} warnings, "
        f"{summary['failures']} failures"
    )


def main(argv: list[str] | None = None) -> int:
    global APP_ROOT, ENV_FILE
    parser = argparse.ArgumentParser(description="Read-only Local Chat installer preflight")
    parser.add_argument("--mode", choices=["install", "update", "doctor"], default="doctor")
    parser.add_argument("--json", action="store_true", help="print JSON instead of text")
    parser.add_argument("--strict", action="store_true", help="treat warnings as failures")
    parser.add_argument("--app-root", default=str(APP_ROOT))
    args = parser.parse_args(argv)

    APP_ROOT = Path(args.app_root)
    ENV_FILE = APP_ROOT / "config" / "app.env"
    settings = read_env()

    check_platform()
    check_python()
    check_disk()
    check_apt()
    check_network_managers(settings)
    check_interfaces(settings)
    check_ports(settings, args.mode)
    check_services()
    check_install(settings, args.mode)
    check_manifest()
    check_database(settings)
    check_clock()
    check_network_access(settings)

    report = build_report(args.mode, args.strict)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_human(report)
    if report["summary"]["failures"]:
        return 1
    if args.strict and report["summary"]["warnings"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
