import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "server" / "setup" / "settings-schema.json"


def _fields():
    return {field["key"]: field for field in json.loads(SCHEMA.read_text(encoding="utf-8"))["fields"]}


def _choice_values(field):
    return {choice["value"] if isinstance(choice, dict) else choice for choice in field["choices"]}


def test_open_access_point_is_allowed():
    fields = _fields()
    assert fields["AP_SECURITY"]["default"] == "open"
    assert {"open", "wpa2"} <= _choice_values(fields["AP_SECURITY"])
    assert fields["AP_PASSPHRASE"]["required_if"] == "AP_SECURITY=wpa2"


def test_both_network_backends_are_available():
    choices = _fields()["AP_NET_BACKEND"]["choices"]
    values = {choice["value"] if isinstance(choice, dict) else choice for choice in choices}
    assert {"auto", "networkmanager", "dhcpcd"} <= values


def test_captive_portal_can_be_configured():
    fields = _fields()
    assert fields["LC_CAPTIVE_PORTAL"]["default"] is True
    assert fields["LC_CAPTIVE_DNS"]["default"] == "wildcard"
    assert fields["LC_AP_NAT"]["default"] == "auto"
    assert fields["AP_ADDRESS"]["default"] == "192.168.4.1"


def test_installer_assets_exist():
    for name in (
        "server/scripts/lc_preflight.py",
        "server/scripts/lc_network.py",
        "server/systemd/lc-hub-dnsmasq.service",
        "server/systemd/lc-hub-hostapd.service",
        "server/systemd/lc-hub-firewall.service",
        "server/systemd/lc-captive-portal.service",
    ):
        assert (ROOT / name).is_file(), name
