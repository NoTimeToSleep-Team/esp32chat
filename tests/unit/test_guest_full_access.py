from __future__ import annotations

import sqlite3
from pathlib import Path

from app.models import ClientKind, UserRole
from app.services.registration import RegistrationService


def _make_db(path: Path) -> Path:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE mode_state(id INTEGER PRIMARY KEY, access_mode TEXT);
            INSERT INTO mode_state(id, access_mode) VALUES (1, 'open');
            CREATE TABLE users(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                login TEXT UNIQUE,
                password_hash TEXT,
                role TEXT,
                status TEXT,
                phone TEXT,
                registration_device_id TEXT,
                created_at_ms INTEGER,
                updated_at_ms INTEGER
            );
            CREATE TABLE sessions(
                id TEXT PRIMARY KEY,
                user_id INTEGER,
                created_at_ms INTEGER,
                expires_at_ms INTEGER,
                revoked_at_ms INTEGER,
                client_kind TEXT,
                device_id TEXT
            );
            """
        )
        connection.commit()
    finally:
        connection.close()
    return path


def _stored_role(db_path: Path, user_id: int) -> str:
    connection = sqlite3.connect(db_path)
    try:
        row = connection.execute(
            "SELECT role FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        assert row is not None
        return str(row[0])
    finally:
        connection.close()


def test_guest_session_keeps_restricted_guest_role_by_default(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path / "default.db")
    result = RegistrationService(db_path).create_guest_session(client_kind=ClientKind.WEB)

    assert result.user.role is UserRole.GUEST
    assert _stored_role(db_path, int(result.user.user_id or 0)) == UserRole.GUEST.value


def test_guest_session_can_be_given_full_user_role(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path / "full.db")
    result = RegistrationService(db_path, guest_full_access=True).create_guest_session(
        client_kind=ClientKind.WEB
    )

    assert result.user.role is UserRole.USER
    assert _stored_role(db_path, int(result.user.user_id or 0)) == UserRole.USER.value
