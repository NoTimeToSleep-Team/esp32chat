# Installing Local Chat Server (v0.1)

> **Packages**: the server is also available as native packages for
> Debian/Ubuntu/Raspberry Pi OS, Fedora and Arch Linux, with signed
> repositories — see [PACKAGES.md](PACKAGES.md). The curl installer below
> remains the reference for the full install flow.

The chat server + web portal for Raspberry Pi 4/5. One command installs
everything: the installer downloads the release archive, asks the setup
questions (download → setup → install), and then lays out the server with the
answers.

## Requirements

- Raspberry Pi 4/5, **Raspberry Pi OS Bookworm or newer, 64-bit** (Python ≥ 3.10).
- Bullseye 64-bit (Python 3.9) is not supported — the installer explains why
  and suggests upgrading.
- Internet access for apt packages and Python dependencies.

## Install (one command)

```bash
curl -fsSL https://github.com/NoTimeToSleep-Team/esp32chat/releases/latest/download/install.sh | sudo bash
```

Run it as any regular user — `sudo` asks for the password once. The installer:

- downloads the release tarball and verifies its sha256;
- runs a read-only preflight (OS, architecture, Python, disk, NetworkManager or
  dhcpcd, wireless interface, ports 53/67/80/18080, existing services, clock);
  `--check` stops after this report;
- installs missing apt packages (waits out busy apt locks, retries);
- **asks the setup questions first** — administrator, Wi-Fi AP backend, open or
  WPA2 network, SSID/address/channel, port, registration mode, autostart,
  optional USB root SSH key (with `--preseed FILE` answers come from a file);
- lays out `/opt/local-chat-server`, creates a venv, installs dependencies;
- generates `app.env` with a random session secret, starts and enables the
  systemd service, waits for `/health`;
- applies the answers: creates the administrator, sets the registration mode,
  configures the access point through NetworkManager or dhcpcd, starts the
  captive portal, enables autostart, and enrolls the USB root key when requested.

Log: `/var/log/lc-install.log`. Re-running = update; `data/` is never wiped.

Options:

```bash
LC_VERSION=0.1.0 curl -fsSL …/install.sh | sudo bash     # pin a version
LC_TARBALL_URL=file:///tmp/lc-server-v0.1.0.tar.gz bash install.sh   # offline/custom
curl -fsSL …/install.sh | sudo bash -s -- --check       # read-only preflight
curl -fsSL …/install.sh | sudo bash -s -- --offline     # reuse installed OS packages and venv; skip apt/pip
curl -fsSL …/install.sh | sudo bash -s -- --no-setup   # skip the wizard
curl -fsSL …/install.sh | sudo bash -s -- --preseed ./preseed.txt   # wizard answers from a file
```

`--offline` is only for a test or an air-gapped update where the apt packages
and the existing venv are already present. It skips package installation, so a
clean machine still needs a normal online install first.

## Setup wizard (whiptail)

Runs during the install, before the server is laid out — the answers decide
how the server is installed, and cancelling (Esc) leaves the system untouched.
Steps: administrator (login/password) → Wi-Fi access point (on/off,
NetworkManager/dhcpcd, open/WPA2, SSID, address, channel, country) → portal
port (18080) → captive portal/DNS/NAT options → registration mode → **start on
boot or start manually** → optional **USB root SSH key** → **start with an
empty server or import data from an export file (path)** → summary → apply.

If the USB root key is enabled, insert the stick after the install. The stick
becomes a physical gate: root SSH is open only while it is inserted, and its
one-time code rotates on each insertion so a copied marker becomes stale. See
`docs/USB_ROOT_KEY.md`; manage keys with `sudo lc keys`.

- `Esc` on any step cancels without changes.
- Re-run: `sudo lc setup` (current values are offered as defaults).
- Default administrator login is `admin`; the password is set in the wizard.
- The session secret is generated automatically.

## Verify after install

`sudo lc doctor` is read-only. It reports the OS, disk, NetworkManager/dhcpcd,
wireless interface, ports 53/67/80/18080, existing services, clock, database,
install channel and the UI hashes from `manifest.json`. A hash mismatch means
the installed `app.js`/`admin.html` do not belong to the same build; reinstall
the matching release instead of mixing files from two builds.

The browser shell is served with `Cache-Control: no-store`, and its static query
string follows the server version, so an old cached `app.js` should not survive
a normal release upgrade.

## Management

```
lc status              service and health
lc setup               re-run the wizard
lc start               start the server now
lc stop                stop the server
lc update              update from a new release (data/ and app.env kept)
lc backup              archive data/ + app.env
lc export [FILE]       bundle data/ + app.env for moving to another server
lc import FILE [--yes] restore an export here (pre-import export to /var/backups)
lc logs                install log + service journal
lc doctor              read-only environment/install diagnostics (--json)
lc network [apply|remove|status]
                       manage the LC-Hub AP, DHCP/DNS, NAT and captive portal
lc keys                root SSH / USB physical-key manager
lc uninstall           remove (data kept); --purge removes everything
lc version             version
```

## Layout

```
/opt/local-chat-server/        code, venv, data/, config/app.env
/etc/systemd/system/local-chat-server.service
/etc/lc-root-key/              optional USB root-key state (root-only)
/usr/local/bin/lc
/usr/local/sbin/lc-usb-key
/var/log/lc-install.log
```

- Service user: `localchat`; the portal listens on `0.0.0.0:<LCS_PORT>` (18080).
- Settings: `config/app.env` (mode 600, contains secrets).

## Schema-driven

All changeable installer settings live in
`server/setup/settings-schema.json` (apt packages, minimum Python, wizard
fields, defaults). The engines (`install_pi.sh`, `wizard.sh`) only read the
manifest: **a new server setting = a new manifest entry; the scripts do not
change.**

## Building the release tarball

```bash
bash server/scripts/make_release_tarball.sh
# dist/lc-server-v0.1.0.tar.gz + .sha256 (server/ only, no data/.venv/__pycache__)
```

## Known limitations (v0.1, pre-release)

- The v0.1 release was verified on a real Raspberry Pi 5 (64-bit): one-command
  install → wizard → health → admin login → update (data kept) → export/import
  between servers → uninstall. The reworked installer adds NetworkManager and
  dhcpcd backends, open AP, a dedicated captive portal and preflight; these
  changes still need a live RPi 5 run.
- The access point supports NetworkManager (`nmcli`) and dhcpcd + hostapd.
  Open networks are allowed; WPA2 is optional. The AP address defaults to
  `192.168.4.1/24`, DHCP to `.10–.254`.
- Fresh installs only; migrating the legacy layout (`/home/gamecat/lc-server`)
  is not supported.
- The wizard is English-only in v0.1.
- The optional USB root-key gate needs a local console/HDMI for recovery if the
  physical key is lost. Its one-time code rotates on each insertion, but a plain
  USB mass-storage device cannot be made mathematically clone-proof; the first
  inserted copy wins. Existing SSH sessions may survive until closed when the
  stick is removed. See `docs/USB_ROOT_KEY.md`.
- `x86_64` is allowed with a warning — for testing only.
