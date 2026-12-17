from __future__ import annotations

from app.config import load_settings


def test_features_default_to_all_modules() -> None:
    settings = load_settings({"LCS_PROFILE": "test", "LCS_RELOAD": "false"})
    assert settings.features == ("chat", "account", "admin", "devices", "blog", "support")


def test_features_can_be_restricted() -> None:
    settings = load_settings(
        {
            "LCS_PROFILE": "test",
            "LCS_RELOAD": "false",
            "LCS_FEATURES": "chat, account, admin",
        }
    )
    assert settings.features == ("chat", "account", "admin")


def test_guest_full_access_defaults_off_and_can_be_enabled() -> None:
    settings = load_settings({"LCS_PROFILE": "test", "LCS_RELOAD": "false"})
    assert settings.guest_full_access is False

    enabled = load_settings(
        {
            "LCS_PROFILE": "test",
            "LCS_RELOAD": "false",
            "LCS_GUEST_FULL_ACCESS": "true",
        }
    )
    assert enabled.guest_full_access is True
