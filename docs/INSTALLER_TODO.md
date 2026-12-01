# Installer TODO

Status legend: `[ ]` planned, `[~]` in progress, `[x]` done, `[!]` blocked.

## Stage 1 — preflight and contract
- [x] Add read-only `lc_preflight.py` (OS, disk, apt, network managers, interfaces, ports, services, install channel, DB, clock, network).
- [x] Add `install_pi.sh --check`.
- [x] Add `lc doctor`.
- [x] Add schema fields: AP backend, open/WPA2 security, AP address, NAT, captive portal/DNS.
- [x] Wizard: open AP allowed; WPA2 password only when needed; AP address validation.
- [x] Update INSTALL.md / README for the new fields.
- [x] Run Python compile + bash syntax checks.
- [x] Add schema/network unit tests (8 passed).

## Stage 2 — network backends
- [x] Add an AP backend that supports NetworkManager and dhcpcd.
- [x] Open and WPA2 AP in both backends.
- [x] Dedicated hostapd/dnsmasq config (no fight with distro units).
- [x] DNS wildcard/probe/off modes.
- [x] NAT auto/yes/no; firewall conflict reporting.
- [x] systemd units for AP/network/portal.
- [x] Apply/remove/status commands.
- [ ] Live validation on RPi (board is disconnected).

## Stage 3 — captive portal
- [x] Fix unit path and install it from `install_pi.sh`.
- [x] Generate portal URL from config.
- [x] Run as unprivileged user with `CAP_NET_BIND_SERVICE`.
- [x] Port 80 preflight/ownership handling.
- [x] Remove from `lc uninstall`.
- [ ] Probe tests for Android/iOS/Windows (manual/live; portal redirect unit test passes).
- [x] Unit test for HTTP redirect (9 tests passed).

## Stage 4 — install/update hardening
- [x] Stop deleting live apt locks; no automatic `--fix-broken`.
- [x] Install-channel detection: curl vs deb/rpm/pacman.
- [x] Pre-update data backup and code rollback in `lc update`/installer.
- [x] Fix `lc backup` (SQLite snapshot, exclude `data/backups`).
- [x] Config migration for old AP password/security keys.
- [x] Uninstall removes all owned units/network/firewall state.
- [x] Package units/dependencies updated for the new network stack.
- [x] Import uses a rename/rollback instead of deleting data first.

## Stage 5 — manifest, UI hashes, tests
- [x] Build manifest: commit/version/UI SHA256/schema version.
- [x] Verify installed static files (`lc doctor`).
- [x] Add `lc doctor` UI checks.
- [x] Cache policy: no-store shell + versioned static query.
- [x] Run unit tests and shell syntax checks (22 passed, 1 skipped in server venv).
- [x] Update docs and known limitations.
- [ ] Run server/API suites and the release tarball build on Linux.

## Stage 6 - second pass
- [x] Beam Contributor (opencode-go/beam-contributor#max) недоступен в стране;
      для ревью использован Iceman Contributor Free.
- [x] Второй агент нашёл 13 дополнительных проблем; все 13 закрыты в коде.
      Исправлены: restart hub-сервисов при apply/upgrade, очистка чужого
      backend при переключении NM<->dhcpcd, IPv6-порты, очистка nft/iptables,
      состояние firewall для удаления, systemd-unit rollback, safety-проверки
      import tar, network/broadcast адрес AP, принадлежность портов по cgroup,
      текст ошибки preflight, package postinst restart. Повторный прогон:
      22 passed, 1 skipped.
- [ ] Живой прогон на RPi 5 (плата отключена): NM/dhcpcd, open/WPA2,
      captive portal на Android/iOS/Windows, reboot. Отдельно проверить
      переключение backend и IPv6-only listener на порту 80.

## Stage 7 - live RPi 5 validation (2026-12-02)
- [x] Deployed the current `main` tree to `EvilPi5` over SSH.
- [x] NetworkManager backend brings up the open `LC-Hub` AP on wlan0.
- [x] Captive portal returns `302` from port 80 to `:18080`; `/health` is OK.
- [x] Reboot: server, dnsmasq, portal and AP come back without manual steps.
- [x] Fixed dnsmasq unit hardening: `AF_UNIX`, `AF_PACKET`, `CAP_SETUID`,
      `CAP_SETGID`, `CAP_CHOWN`.
- [x] Installer removes a foreign NetworkManager `unmanaged-devices=wlan0`
      rule (with a backup) so the AP profile can activate.
- [x] Open AP uses no WEP/`key-mgmt none`; the `nmcli` profile activates cleanly.
- [x] `install_pi.sh --offline --no-setup` is usable for an air-gapped update.
- [x] Admin login and `/admin/users` checked with a temporary account, then removed.
- [x] `lc backup` creates a small archive and excludes `data/backups`.
- [x] Chat access regression suite: 38 passed, 0 failed against the board.
- [ ] dhcpcd backend (not installed on this board; NetworkManager is active).
- [ ] WPA2 profile on a real client (AP open mode was validated).
- [ ] Android/iOS/Windows captive-portal probes.
- [ ] Release tarball build and remaining server/API suites on Linux.
- [x] Retired the old `lc-network-boot`, `lc-daily-restart`, `wlan0-ip`,
      `lc-iptables-restore` and `lc-backup.timer` units during apply/update.
- [x] `lc doctor` treats the running install's own ports as `INFO`, not four
      hard failures (0 failures on the board).