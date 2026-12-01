import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "server" / "scripts" / "lc_network.py"


def load_module(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("lc_network_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "wireless_interfaces", lambda: ["wlan0"])
    monkeypatch.setattr(module, "default_route_interface", lambda: "eth0")
    module.HUB_DIR = tmp_path
    module.DNSMASQ_CONF = tmp_path / "dnsmasq.conf"
    module.HOSTAPD_CONF = tmp_path / "hostapd.conf"
    module.NETWORK_ENV = tmp_path / "network.env"
    module.STATE_FILE = tmp_path / "state.json"
    return module


def base_config(module):
    return {
        "ap_enabled": True,
        "backend": "auto",
        "security": "open",
        "ssid": "LC-Hub",
        "address": "192.168.4.1",
        "passphrase": "",
        "channel": "6",
        "country": "RU",
        "nat": "auto",
        "portal": True,
        "dns_mode": "wildcard",
        "portal_port": 18080,
        "ap_iface": "wlan0",
        "uplink": "eth0",
        "env": {},
    }


def test_open_network_does_not_need_password(monkeypatch, tmp_path):
    module = load_module(monkeypatch, tmp_path)
    module.validate(base_config(module))


def test_wpa2_requires_long_enough_password(monkeypatch, tmp_path):
    module = load_module(monkeypatch, tmp_path)
    cfg = base_config(module)
    cfg.update({"security": "wpa2", "passphrase": "short"})
    with pytest.raises(SystemExit):
        module.validate(cfg)


def test_network_and_broadcast_addresses_are_rejected(monkeypatch, tmp_path):
    module = load_module(monkeypatch, tmp_path)
    for value in ("192.168.4.0", "192.168.4.255"):
        cfg = base_config(module)
        cfg["address"] = value
        with pytest.raises(SystemExit):
            module.validate(cfg)


def test_dhcp_range_excludes_ap_address(monkeypatch, tmp_path):
    module = load_module(monkeypatch, tmp_path)
    assert module.dhcp_range("192.168.4.1") == ("192.168.4.10", "192.168.4.254")
    assert module.dhcp_range("192.168.4.10") == ("192.168.4.11", "192.168.4.254")
    assert module.dhcp_range("192.168.4.254") == ("192.168.4.10", "192.168.4.253")


def test_dnsmasq_wildcard_and_probe(monkeypatch, tmp_path):
    module = load_module(monkeypatch, tmp_path)
    cfg = base_config(module)
    module.write_dnsmasq(cfg)
    text = module.DNSMASQ_CONF.read_text(encoding="utf-8")
    assert "address=/#/192.168.4.1" in text
    assert "dhcp-range=192.168.4.10,192.168.4.254" in text

    cfg["dns_mode"] = "probe"
    module.write_dnsmasq(cfg)
    text = module.DNSMASQ_CONF.read_text(encoding="utf-8")
    assert "address=/#/192.168.4.1" not in text
    assert "captive.apple.com" in text


def test_hostapd_open_vs_wpa2(monkeypatch, tmp_path):
    module = load_module(monkeypatch, tmp_path)
    cfg = base_config(module)
    module.write_hostapd(cfg)
    assert "wpa=" not in module.HOSTAPD_CONF.read_text(encoding="utf-8")

    cfg.update({"security": "wpa2", "passphrase": "correct horse"})
    module.write_hostapd(cfg)
    text = module.HOSTAPD_CONF.read_text(encoding="utf-8")
    assert "wpa=2" in text
    assert "wpa_passphrase=correct horse" in text
