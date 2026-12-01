# Local Chat Server

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](server/pyproject.toml)
[![GitHub release](https://img.shields.io/github/v/release/NoTimeToSleep-Team/esp32chat)](https://github.com/NoTimeToSleep-Team/esp32chat/releases)

Self-hosted chat for a private local network. A Raspberry Pi runs the server and
the web portal; the same portal and ESP32-based devices (starting with the
M5Cardputer) connect to it as chat clients over HTTP and WebSocket. Everything
lives on your own hardware — no cloud services, no external accounts.

- [Features](#features)
- [Hardware clients](#hardware-clients)
- [Install (Raspberry Pi)](#install-raspberry-pi)
- [Management](#management)
- [On-device layout](#on-device-layout)
- [Repository layout](#repository-layout)
- [Development](#development)
- [Releases](#releases)
- [Documentation](#documentation)
- [Status](#status)
- [License](#license)

## Features

The server is the first public component of the product. The current version is
defined in `server/app/version.py` and shown by `lc version`.

**Accounts and access**

- Registration in open mode, or by application when the server runs in closed
  mode (admins review the queue).
- Login with session tokens; guest access is available only for web clients.
- Roles: user / moderator / admin, with per-user restrictions and a device
  blacklist enforced at sign-in and registration.

**Chat**

- Direct chats and private rooms (optional 6-digit room code to join).
- Public and private groups/channels: private ones are invite-only (invite links
  or approved join requests), public ones are discoverable by `@username`.
- Chat settings for owners: title, description, avatar, visibility, slow mode,
  history visibility, join-request queue.
- Mentions with @-autocomplete and tap-to-open profiles.
- Responsive UI: phone-first single column, two-pane layout (chat list + chat)
  on tablets/desktop from 940px, compact chrome for landscape phones.
- Custom chat limits: up to 5 per user, unlimited for admins; DMs do not count
  toward this limit. Guests can create DMs and join public custom chats, but
  cannot create group chats; admins can access all chats.
- Message history, media attachments, chat avatars. The account page lists the
  user's files, storage quota and lets the owner delete an unused attachment.
- Realtime delivery over WebSocket (`/realtime/chat/{chat_id}`); the web app
  uses it for the active chat and keeps HTTP polling as a fallback.

**Admin panel** (`/admin`)

- User management: ban / unban, temporary block, device blacklist, delete.
- Content: applications queue, support queue, blog publishing.
- Access-mode switch (open / closed registration).
- Reports, warnings and moderation tools.
- Chat-only web administration: host, network, service, RFID and hardware
  controls are deliberately not exposed to browser sessions, including admins.

**Interface languages**

- The web app and the admin panel support Russian and English. The switcher is
  on the login screen and in the account / profile page (the admin panel has a
  RU/EN button in the top bar). The first visit picks the language from the
  browser locale; the choice is remembered.

**Security baseline**

- Global and per-route rate limiting.
- Login brute-force guard (per-IP attempt budget with temporary blocks).
- Security events are written to the `audit_log`.
- Optional physical USB root key: an enrolled stick starts the SSH daemon
  when inserted and stops it when removed. Its one-time code rotates on every
  insertion, so a copied marker becomes invalid after the next use. Root still
  authenticates with a normal OpenSSH public key. See `docs/USB_ROOT_KEY.md`.

**Ops safety**

- Host operations are local-only: use a root TTY/SSH session and
  `sudo lc-operator` for service restarts, reboot or shutdown.
- The web admin panel has no system, network, hardware or reboot endpoints.
- Application backup/incident records are not a browser-operated host control
  plane.
- Nightly local backups are installed as a systemd timer with seven-day
  rotation and archive verification; `lc status` shows the latest backup.

**Install & management**

- One-command installer with an English setup wizard.
- systemd service — start on boot or start manually (your choice in the wizard).
- `lc` management CLI: status, setup, update, backup, logs, keys, uninstall.

## Hardware clients

Firmware for ESP32-based devices lives in `firmware/`. The first target is the
**M5Cardputer** (PlatformIO project with a small screen and keyboard); the
roadmap then adds M5StickC Plus 2, T-Embed CC1101 and Flipper Zero. Clients talk
to the server over HTTP + WebSocket, and the message formats are pinned in
`contracts/`.

## Install (Raspberry Pi)

### Requirements

- Raspberry Pi 4/5, 64-bit. Raspberry Pi OS Bookworm or newer
  (Debian 13 trixie is verified; Python ≥ 3.10 is required).
- Internet access during installation (apt packages + Python wheels).
- Bullseye 64-bit (Python 3.9) is not supported — the installer explains why
  and suggests upgrading.

### One command

```bash
curl -fsSL https://github.com/NoTimeToSleep-Team/esp32chat/releases/latest/download/install.sh | sudo bash
```

Run it as any regular user — `sudo` asks for the password once. The installer:

1. downloads the release archive and verifies its sha256;
2. checks OS / architecture / Python / disk space and installs missing apt
   packages (waits out busy apt locks);
3. lays out `/opt/local-chat-server`, creates a venv and installs dependencies;
4. generates `config/app.env` with a random session secret, starts the systemd
   service and waits for `/health`;
5. launches the setup wizard.

Install log: `/var/log/lc-install.log`. Re-running the installer acts as an
update; `data/` is never wiped.

### Setup wizard

The whiptail wizard (English-only in v0.1) walks through:

- administrator account (login + password);
- Wi-Fi access point (on/off, NetworkManager or dhcpcd, open or WPA2, SSID,
  address, channel, country);
- portal port (default 18080), captive portal and DNS/NAT options;
- registration mode (open / closed);
- start on boot or start manually;
- optional USB root SSH key (insert a stick with `*.pub` keys, or let the
  installer create a new key on the stick; its code rotates on each insertion);
- summary and apply.

The wizard can be re-run anytime with `sudo lc setup`; current values are
offered as defaults.

If the USB root key is enabled, the installer asks for the stick after the
server is installed. The stick becomes a physical gate: SSH is open only while
it is inserted, and its one-time code rotates on every insertion. Manage keys
later with `sudo lc keys`.

### Installer options

```bash
# pin a version
LC_VERSION=0.1.0 curl -fsSL https://github.com/NoTimeToSleep-Team/esp32chat/releases/latest/download/install.sh | sudo bash

# skip the wizard (install only)
curl -fsSL https://github.com/NoTimeToSleep-Team/esp32chat/releases/latest/download/install.sh | sudo bash -s -- --no-setup

# wizard answers from a file
curl -fsSL https://github.com/NoTimeToSleep-Team/esp32chat/releases/latest/download/install.sh | sudo bash -s -- --preseed ./preseed.txt

# offline / custom archive
LC_TARBALL_URL=file:///tmp/lc-server-v0.1.0.tar.gz bash install.sh
```

After install the portal is available at `http://<pi-address>:18080`.

### Packages (apt / dnf / pacman)

Native packages with signed repositories are an alternative to the curl
installer — same wizard, same `lc`, same `/opt/local-chat-server`, and an
existing curl install can switch in place.

```bash
# Debian 12/13, Ubuntu 22.04/24.04, Raspberry Pi OS (arm64 + amd64)
curl -fsSL https://notimetosleep-team.github.io/esp32chat/setup-apt.sh | sudo sh

# Fedora 41/42 (x86_64 + aarch64)
sudo dnf install https://notimetosleep-team.github.io/esp32chat/rpm/local-chat-release-1-1.noarch.rpm

# Arch Linux (x86_64)
curl -fsSL https://notimetosleep-team.github.io/esp32chat/setup-arch.sh | sudo sh
```

After the one-time repository setup the standard commands work everywhere:
`sudo apt install local-chat`, `sudo dnf install local-chat`,
`sudo pacman -S local-chat`. Updates come from the system package manager;
data and configuration survive upgrades and removal. Details, signing key and
troubleshooting: [docs/PACKAGES.md](docs/PACKAGES.md).

## Management

`lc` manages the installation (installed as `/usr/local/bin/lc`):

| Command | What it does |
| --- | --- |
| `lc status` | service and portal status |
| `lc setup` | run the setup wizard (current values as defaults) |
| `lc start` / `lc stop` | start / stop the server now |
| `lc update` | update from the newest release (`data/` and `app.env` are kept) |
| `lc backup` | archive `data/` + `app.env` |
| `lc export [FILE]` | bundle `data/` + `app.env` for moving to another server (a `.sha256` is written too) |
| `lc import FILE [--yes]` | restore an export on this server (checks the checksum, keeps a safety backup) |
| `lc logs` | install log and service journal |
| `lc doctor` | read-only environment/install diagnostics (`--json` for automation) |
| `lc keys` | root SSH key manager and USB physical-key gate (list/add/new/remove) |
| `lc uninstall` | remove the service; `data/` is kept (`--purge` removes everything) |
| `lc version` | server version |
Don't mix them with ls Linux command!

### Moving the server to another device

```bash
# on the old server
sudo lc export /tmp/lc-export.tar.gz

# copy /tmp/lc-export.tar.gz (+ its .sha256) to the new device,
# install the server there (one command), then:
sudo lc import /tmp/lc-export.tar.gz
```

The export contains the database, uploads, avatars and settings. `lc import`
verifies the checksum, exports the current data to `/var/backups/` first (when
it is not empty — roll back any time with `sudo lc import <that file> --yes`),
and restarts the service. The setup wizard can also import an export file
directly during a fresh install ("Start the server with: data from an export
file").

## On-device layout

```
/opt/local-chat-server/        code, venv, data/, config/app.env
/etc/systemd/system/local-chat-server.service
/etc/lc-root-key/              optional USB root-key state (root-only)
/usr/local/bin/lc
/usr/local/sbin/lc-usb-key     udev helper for the USB root key
/var/log/lc-install.log
```

- Service user: `localchat`; the portal listens on `0.0.0.0:<LCS_PORT>` (18080).
- Settings live in `config/app.env` (mode 600, contains secrets).

## Repository layout

| Path | Contents |
| --- | --- |
| `server/` | FastAPI server, web portal, SQLite migrations, installer (`setup/`), `lc` CLI, systemd units |
| `server/app/` | application code — API routers, services, models, realtime transport, templates/static UI |
| `firmware/` | ESP32 client firmware (M5Cardputer first) and the bridge |
| `contracts/` | message and sync contracts shared by server and firmware |
| `tests/` | server API suites (`tests/server`) and browser UI checks (`tests/ui`) |
| `docs/` | installation guide, architecture, glossary, device matrix |
| `scripts/` | development and deployment helpers |
| `prompts/` | prompt sources used to build the project |

## Development

Run the server locally:

```bash
cd server
python -m pip install -e ".[dev]"
uvicorn app.main:app --reload --no-proxy-headers
```

Useful endpoints:

- `GET /health`, `GET /health/ready` — liveness / readiness;
- `POST /auth/login`, `POST /auth/register` — auth API;
- `GET /realtime/chat/{chat_id}?session_token=…` — WebSocket transport
  (`ping`, `chat.history`, `chat.send` in; `realtime.connected`,
  `chat.message`, `chat.history`, `chat.ack`, `error` out).

Tests: `tests/server` are Python scripts that talk to a running server
(`LC_BASE`, `LC_ADMIN_PASSWORD` env vars point to a device); `tests/ui` are
browser checks against a live portal (`tests/ui/README.md` explains the setup).

Build the release tarball:

```bash
bash server/scripts/make_release_tarball.sh
# → dist/lc-server-v<version>.tar.gz + .sha256 (server/ only; no data/.venv/__pycache__)
```

## Releases

Release tags live on `main` (e.g. `v0.1.0`). Every release publishes:

- `install.sh` — the standalone bootstrap installer;
- `lc-server-v<version>.tar.gz` — the server archive;
- `lc-server-v<version>.tar.gz.sha256` — checksum.

`lc update` on a device pulls the newest release. Older releases stay available
on the releases page.

## Documentation

- `docs/INSTALL.md` — full install guide: requirements, options, wizard,
  management, uninstall and known limitations.
- `docs/USB_ROOT_KEY.md` — physical USB gate for root SSH, key manager and
  recovery.
- `docs/architecture.md` — server architecture and data flows.
- `docs/PERFORMANCE.md` — execution model, thread-pool and SQLite tuning.
- `docs/device-matrix.md` — device roles and constraints.
- `docs/glossary.md` — project terms.

## Status

The server and web portal are the primary deliverable; the current version is
shown by `lc version`. Hardware firmware is in early development. The installer
now supports NetworkManager and dhcpcd, open and WPA2 access points, a dedicated
captive portal and verified UI hashes. Remaining limitations (live RPi
validation of the reworked network stack, fresh installs only) are listed at the
end of `docs/INSTALL.md`.

## License

MIT — see [LICENSE](LICENSE).
