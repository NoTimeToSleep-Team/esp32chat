#!/usr/bin/env bash
# lc — Local Chat Server management commands (v0.1).
# Installed as a symlink to /usr/local/bin/lc (see install_pi.sh).
#
#   lc status     — service + health check
#   lc setup      — re-run the setup wizard (sudo)
#   lc start      — start the server now (sudo)
#   lc stop       — stop the server (sudo)
#   lc update     — update from a new release tarball (data/ and app.env are kept)
#   lc backup     — archive data/ and app.env
#   lc export     — bundle data/ + app.env for moving to another server
#   lc import     — restore an export on this server (safety backup first)
#   lc logs       — install log + service journal
#   lc doctor     — read-only environment/install diagnostics
#   lc keys       — root SSH key manager + USB physical-key gate
#   lc uninstall  — stop and remove (data kept; --purge removes everything)
#   lc version    — server version
set -euo pipefail

APP_ROOT="${APP_ROOT:-/opt/local-chat-server}"
SERVICE_NAME="local-chat-server"
APP_USER="${APP_USER:-localchat}"
APP_GROUP="${APP_GROUP:-localchat}"
ENV_FILE="${APP_ROOT}/config/app.env"
INSTALL_LOG="/var/log/lc-install.log"

require_root() {
    if [[ "${EUID}" -ne 0 ]]; then
        echo "Root required: sudo lc $1" >&2
        exit 1
    fi
}

port() {
    local p
    p="$(sed -n 's/^LCS_PORT=//p' "${ENV_FILE}" 2>/dev/null | tail -1 || true)"
    echo "${p:-18080}"
}

# How this server was installed: curl tarball (default) or a system package.
# Package installs are updated/removed by the system package manager; the
# tarball updater must not fight dpkg/rpm/pacman over the same files.
install_channel() {
    local ch
    ch="$(sed -n 's/^LC_INSTALL_CHANNEL=//p' "${ENV_FILE}" 2>/dev/null | tail -1 || true)"
    echo "${ch:-curl}"
}

systemd_ok() {
    command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]
}

restore_units_from_code() {
    local unit
    for unit in local-chat-server.service local-chat-backup.service \
        local-chat-backup.timer lc-captive-portal.service lc-hub-dnsmasq.service \
        lc-hub-hostapd.service lc-hub-firewall.service; do
        if [[ -f "${APP_ROOT}/systemd/${unit}" ]]; then
            install -m 0644 "${APP_ROOT}/systemd/${unit}" "/etc/systemd/system/${unit}"
        else
            rm -f "/etc/systemd/system/${unit}"
        fi
    done
    systemctl daemon-reload 2>/dev/null || true
}

cmd_status() {
    echo "Local Chat Server"
    echo "  version: $(cmd_version)"
    case "$(install_channel)" in
        deb)    echo "  install: deb package (apt)" ;;
        rpm)    echo "  install: rpm package (dnf)" ;;
        pacman) echo "  install: pacman package" ;;
        *)      echo "  install: curl installer" ;;
    esac
    if systemd_ok; then
        echo "  service: $(systemctl is-active ${SERVICE_NAME})"
    else
        echo "  service: systemd not available"
    fi
    echo "  port:    $(port)"
    if curl -fsS "http://127.0.0.1:$(port)/health" >/dev/null 2>&1; then
        echo "  health:  ok (http://127.0.0.1:$(port)/health)"
    else
        echo "  health:  NOT RESPONDING"
    fi
    local last_backup
    last_backup="$(ls -1t "${APP_ROOT}/data/backups"/lc-backup-*.tar.gz 2>/dev/null | head -1 || true)"
    if [[ -n "${last_backup}" ]]; then
        echo "  backup:  $(basename "${last_backup}") ($(du -h "${last_backup}" | cut -f1), $(date -d "@$(stat -c %Y "${last_backup}")" '+%Y-%m-%d %H:%M'))"
    else
        echo "  backup:  none yet"
    fi
}

cmd_setup() {
    require_root setup
    if [[ ! -f "${APP_ROOT}/setup/wizard.sh" ]]; then
        echo "Wizard not found: ${APP_ROOT}/setup/wizard.sh" >&2
        exit 1
    fi
    exec bash "${APP_ROOT}/setup/wizard.sh" "$@"
}

cmd_start() {
    require_root start
    if ! systemd_ok; then
        echo "systemd is not available on this system" >&2
        exit 1
    fi
    systemctl start "${SERVICE_NAME}"
    echo "Server started (port $(port))"
}

cmd_stop() {
    require_root stop
    if ! systemd_ok; then
        echo "systemd is not available on this system" >&2
        exit 1
    fi
    systemctl stop "${SERVICE_NAME}"
    echo "Server stopped"
}

cmd_version() {
    sed -n 's/^__version__ = "\([^"]*\)"/\1/p' "${APP_ROOT}/app/version.py" 2>/dev/null | head -1 || true
}

cmd_update() {
    require_root update
    case "$(install_channel)" in
        deb)
            echo "This installation is managed by apt — update it with the system package manager:" >&2
            echo "  sudo apt update && sudo apt install --only-upgrade local-chat" >&2
            exit 1
            ;;
        rpm)
            echo "This installation is managed by dnf — update it with the system package manager:" >&2
            echo "  sudo dnf upgrade local-chat" >&2
            exit 1
            ;;
        pacman)
            echo "This installation is managed by pacman — update it with the system package manager:" >&2
            echo "  sudo pacman -Syu local-chat" >&2
            exit 1
            ;;
    esac
    # shellcheck disable=SC1091
    . "${APP_ROOT}/setup/lib.sh"

    LC_WORK="$(mktemp -d)"
    trap '[[ -n "${LC_WORK:-}" ]] && rm -rf "${LC_WORK}"' EXIT
    lc_log "downloading the new release…"
    LC_PKG_ROOT="$(lc_fetch_release "${LC_WORK}")"

    local new_version current_version code_backup newer
    new_version="$(sed -n 's/^__version__ = "\([^"]*\)"/\1/p' "${LC_PKG_ROOT}/server/app/version.py" | head -1 || true)"
    current_version="$(cmd_version)"
    if [[ -n "${new_version}" && -n "${current_version}" ]]; then
        newer="$(printf '%s\n%s\n' "${new_version}" "${current_version}" | sort -V | tail -1)"
        if [[ "${newer}" == "${current_version}" && "${new_version}" != "${current_version}" \
            && "${LC_ALLOW_DOWNGRADE:-0}" != "1" ]]; then
            echo "Refusing to downgrade ${current_version} -> ${new_version} (set LC_ALLOW_DOWNGRADE=1 to force)" >&2
            exit 1
        fi
    fi

    # Data + app.env snapshot first; it is the recovery point if the update
    # starts a migration and then fails.
    lc_log "creating a pre-update backup"
    cmd_backup >/dev/null

    code_backup=""
    if [[ -d "${APP_ROOT}/app" ]]; then
        mkdir -p /var/backups
        code_backup="/var/backups/lc-update-code-$(date +%Y%m%d-%H%M%S).tar.gz"
        lc_log "saving the current code to ${code_backup}"
        local code_paths=(app migrations scripts systemd setup pyproject.toml config/app.env)
        [[ -f "${APP_ROOT}/manifest.json" ]] && code_paths+=(manifest.json)
        tar -czf "${code_backup}" -C "${APP_ROOT}" "${code_paths[@]}" 2>/dev/null || true
        if [[ ! -s "${code_backup}" ]]; then
            code_backup=""
        fi
    fi

    lc_log "updating the code (data/ and app.env are preserved)"
    if ! SOURCE_ROOT="${LC_PKG_ROOT}/server" \
        bash "${LC_PKG_ROOT}/server/scripts/install_pi.sh" --no-setup; then
        if [[ -n "${code_backup}" && -f "${code_backup}" ]]; then
            echo "Update failed — restoring the previous code from ${code_backup}" >&2
            tar -xzf "${code_backup}" -C "${APP_ROOT}" 2>/dev/null || true
            restore_units_from_code
            systemctl restart "${SERVICE_NAME}" 2>/dev/null || true
        fi
        echo "Update failed. Data backup: see ${APP_ROOT}/data/backups/lc-backup-*" >&2
        exit 1
    fi
    lc_log "update complete: $(cmd_version)"
}

cmd_backup() {
    require_root backup
    local stamp out tmpdir db archive
    stamp="$(date +%Y%m%d-%H%M%S)"
    mkdir -p "${APP_ROOT}/data/backups"
    out="${APP_ROOT}/data/backups/lc-backup-${stamp}.tar.gz"
    tmpdir="$(mktemp -d)"
    archive="${tmpdir}/backup.tar"
    db="${APP_ROOT}/data/sqlite/local_chat.db"
    trap 'rm -rf "${tmpdir}"' RETURN

    # A plain tar of a live SQLite database can capture a half-written WAL.
    # Use the SQLite backup API for a consistent snapshot, then put that file
    # into the archive instead of the live database.
    if [[ -f "${db}" ]]; then
        mkdir -p "${tmpdir}/data/sqlite"
        python3 - "${db}" "${tmpdir}/data/sqlite/local_chat.db" <<'PY'
import sqlite3
import sys

source = sqlite3.connect(sys.argv[1])
target = sqlite3.connect(sys.argv[2])
try:
    source.backup(target)
finally:
    target.close()
    source.close()
PY
    fi

    # The output archive lives inside data/backups; exclude the whole
    # directory so tar never tries to archive the file it is writing.
    tar -cf "${archive}" -C "${APP_ROOT}" \
        --exclude='data/backups' --exclude='data/logs' --exclude='data/incidents' \
        --exclude='data/sqlite/local_chat.db*' \
        data 2>/dev/null || true
    if [[ -f "${APP_ROOT}/config/app.env" ]]; then
        tar -rf "${archive}" -C "${APP_ROOT}" config/app.env 2>/dev/null || true
    fi
    if [[ -f "${tmpdir}/data/sqlite/local_chat.db" ]]; then
        tar -rf "${archive}" -C "${tmpdir}" data/sqlite/local_chat.db 2>/dev/null || true
    fi
    if [[ ! -s "${archive}" ]]; then
        rm -f "${archive}" "${out}"
        echo "Backup source data is empty" >&2
        exit 1
    fi
    gzip -c "${archive}" > "${out}" || {
        rm -f "${out}"
        echo "Backup compression failed" >&2
        exit 1
    }
    if ! tar -tzf "${out}" >/dev/null 2>&1; then
        rm -f "${out}"
        echo "Backup verification failed; archive removed" >&2
        exit 1
    fi
    chmod 600 "${out}"
    # Keep the seven newest nightly archives; older ones are rotated out.
    ls -1t "${APP_ROOT}/data/backups"/lc-backup-*.tar.gz 2>/dev/null \
        | tail -n +8 | xargs -r rm -f --
    trap - RETURN
    rm -rf "${tmpdir}"
    echo "Backup created: ${out}"
}

# True when the server holds real data (users or chat messages).
data_present() {
    local db="${APP_ROOT}/data/sqlite/local_chat.db"
    [[ -f "${db}" ]] || return 1
    python3 - "${db}" <<'PY' 2>/dev/null
import sqlite3, sys
try:
    c = sqlite3.connect(sys.argv[1])
    users = c.execute("select count(*) from users").fetchone()[0]
    try:
        messages = c.execute("select count(*) from chat_messages").fetchone()[0]
    except Exception:
        messages = 0
    sys.exit(0 if (users or messages) else 1)
except Exception:
    sys.exit(1)
PY
}

# Builds an export archive (data + config/app.env + EXPORT_INFO) with a .sha256.
# Call it with the service stopped for a consistent sqlite snapshot.
make_export_archive() {
    local out="$1" info_dir
    info_dir="$(mktemp -d)"
    {
        echo "Local Chat Server export"
        echo "version: $(cmd_version)"
        echo "date: $(date -u '+%Y-%m-%dT%H:%M:%SZ')"
        echo "host: $(hostname)"
    } > "${info_dir}/EXPORT_INFO.txt"
    mkdir -p "$(dirname "${out}")"
    if ! tar -czf "${out}" -C "${APP_ROOT}" \
        --exclude='data/backups' --exclude='data/logs' --exclude='data/incidents' \
        data config/app.env \
        -C "${info_dir}" EXPORT_INFO.txt; then
        rm -rf "${info_dir}"
        rm -f "${out}"
        return 1
    fi
    rm -rf "${info_dir}"
    ( cd "$(dirname "${out}")" && sha256sum "$(basename "${out}")" ) > "${out}.sha256"
    chmod 600 "${out}" "${out}.sha256" 2>/dev/null || true
    return 0
}

cmd_export() {
    require_root export
    local stamp out stopped=0 ok=1
    stamp="$(date +%Y%m%d-%H%M%S)"
    out="${1:-${APP_ROOT}/data/backups/lc-export-${stamp}.tar.gz}"

    # A consistent sqlite snapshot: stop the server while the archive is built.
    if systemd_ok && systemctl is-active --quiet "${SERVICE_NAME}"; then
        echo "Stopping the server for a consistent snapshot…"
        if systemctl stop "${SERVICE_NAME}"; then stopped=1; fi
    fi
    make_export_archive "${out}" || ok=0
    if [[ "${stopped}" == "1" ]]; then
        systemctl start "${SERVICE_NAME}" 2>/dev/null || true
    fi
    if [[ "${ok}" != "1" ]]; then
        echo "Export failed" >&2
        exit 1
    fi
    echo "Export created: ${out}"
    echo "  size:   $(du -h "${out}" | cut -f1)"
    echo "  sha256: $(cut -d' ' -f1 "${out}.sha256")"
    echo "Copy the file (and its .sha256) to the other server and run there:"
    echo "  sudo lc import $(basename "${out}")"
}

cmd_import() {
    require_root import
    local src="" assume_yes=0 arg listing info_ver newer="" pre stopped=0 tmp ok=1 old_data=""
    for arg in "$@"; do
        case "${arg}" in
            --yes) assume_yes=1 ;;
            *) src="${arg}" ;;
        esac
    done
    [[ -n "${src}" ]] || { echo "usage: sudo lc import <export-file.tar.gz> [--yes]" >&2; exit 2; }
    [[ -f "${src}" ]] || { echo "not found: ${src}" >&2; exit 2; }

    if [[ -f "${src}.sha256" ]]; then
        ( cd "$(dirname "${src}")" && sha256sum -c "$(basename "${src}").sha256" ) >&2 \
            || { echo "checksum mismatch — refusing to import" >&2; exit 1; }
    fi
    listing="$(tar -tzf "${src}" 2>/dev/null || true)"
    if ! grep -q '^data/sqlite/' <<< "${listing}"; then
        echo "this file does not look like an LC export (no data/sqlite inside)" >&2
        exit 1
    fi
    if grep -Eq '(^|/)\.\.(/|$)|^/' <<< "${listing}"; then
        echo "refusing to import: archive contains an absolute or parent path" >&2
        exit 1
    fi
    if ! tar -tvzf "${src}" 2>/dev/null \
        | awk 'substr($0,1,1) != "-" && substr($0,1,1) != "d" { exit 1 }'; then
        echo "refusing to import: archive contains links or special files" >&2
        exit 1
    fi

    info_ver="$(tar -xzOf "${src}" EXPORT_INFO.txt 2>/dev/null | sed -n 's/^version: //p' | head -1 || true)"
    if [[ -n "${info_ver}" && "${info_ver}" != "$(cmd_version)" ]]; then
        newer="$(printf '%s\n%s\n' "${info_ver}" "$(cmd_version)" | sort -V | tail -1)"
        if [[ "${newer}" == "${info_ver}" ]]; then
            echo "WARNING: the export is from a newer version (${info_ver} vs $(cmd_version))." >&2
            echo "         Run 'sudo lc update' first if the import misbehaves." >&2
        fi
    fi

    echo "Import: ${src}"
    [[ -n "${info_ver}" ]] && echo "  exported from version: ${info_ver}"
    echo "  local version:         $(cmd_version)"
    echo "The current data will be REPLACED (an export of it is saved to /var/backups first, when it is not empty)."
    if [[ "${assume_yes}" != "1" ]]; then
        read -r -p "Type yes to continue: " answer
        [[ "${answer}" == "yes" ]] || { echo "Cancelled"; exit 0; }
    fi

    # Stop first: the pre-import export must be a consistent snapshot.
    if systemd_ok && systemctl is-active --quiet "${SERVICE_NAME}"; then
        if systemctl stop "${SERVICE_NAME}"; then stopped=1; fi
    fi

    pre=""
    if data_present; then
        pre="/var/backups/lc-pre-import-$(date +%Y%m%d-%H%M%S).tar.gz"
        mkdir -p /var/backups
        if ! make_export_archive "${pre}"; then
            echo "ERROR: the pre-import backup could not be created — refusing to import." >&2
            if [[ "${stopped}" == "1" ]]; then systemctl start "${SERVICE_NAME}" 2>/dev/null || true; fi
            exit 1
        fi
        echo "Pre-import export: ${pre}"
        echo "  to roll back:   sudo lc import ${pre} --yes"
    else
        echo "No existing data — skipping the pre-import export."
    fi

    tmp="$(mktemp -d)"
    old_data=""
    if ! tar --no-same-owner --no-same-permissions -xzf "${src}" -C "${tmp}"; then
        ok=0
    elif [[ ! -d "${tmp}/data" || -L "${tmp}/data" ]]; then
        ok=0
    elif [[ -e "${tmp}/config/app.env" && ( ! -f "${tmp}/config/app.env" || -L "${tmp}/config/app.env" ) ]]; then
        ok=0
    else
        old_data="${APP_ROOT}/data.import-old-$(date +%Y%m%d-%H%M%S)"
        if ! mv "${APP_ROOT}/data" "${old_data}"; then
            ok=0
        elif ! mv "${tmp}/data" "${APP_ROOT}/data"; then
            mv "${old_data}" "${APP_ROOT}/data" 2>/dev/null || true
            old_data=""
            ok=0
        else
            if [[ -f "${tmp}/config/app.env" ]]; then
                install -m 0600 -o root -g root "${tmp}/config/app.env" "${APP_ROOT}/config/app.env"
            fi
            chown -R "${APP_USER}:${APP_GROUP}" "${APP_ROOT}/data" 2>/dev/null || true
        fi
    fi
    rm -rf "${tmp}"
    if [[ "${ok}" == "1" && -n "${old_data}" ]]; then
        rm -rf "${old_data}"
    elif [[ -n "${old_data}" && -d "${old_data}" && ! -d "${APP_ROOT}/data" ]]; then
        mv "${old_data}" "${APP_ROOT}/data" 2>/dev/null || true
    fi

    if [[ "${stopped}" == "1" || "${ok}" == "1" ]]; then
        systemctl start "${SERVICE_NAME}" 2>/dev/null || true
    fi
    if [[ "${ok}" != "1" ]]; then
        echo "Import failed — the old data is intact (see the safety backup)." >&2
        exit 1
    fi

    local i
    for i in $(seq 1 30); do
        if curl -fsS "http://127.0.0.1:$(port)/health" >/dev/null 2>&1; then break; fi
        sleep 2
    done
    if curl -fsS "http://127.0.0.1:$(port)/health" >/dev/null 2>&1; then
        echo "Import finished — the server is up: http://127.0.0.1:$(port)/"
    else
        echo "Import finished, but /health is not answering yet — check: lc logs" >&2
    fi
}

cmd_logs() {
    echo "=== install log (${INSTALL_LOG}) ==="
    if [[ -f "${INSTALL_LOG}" ]]; then
        tail -n 80 "${INSTALL_LOG}"
    else
        echo "(empty)"
    fi
    echo ""
    echo "=== service ${SERVICE_NAME} (last 100 lines) ==="
    if systemd_ok; then
        journalctl -u "${SERVICE_NAME}" -n 100 --no-pager 2>/dev/null || true
    else
        tail -n 100 "${APP_ROOT}/data/logs/smoke-server.log" 2>/dev/null || echo "(no log)"
    fi
}

cmd_doctor() {
    require_root doctor
    local py="${APP_ROOT}/.venv/bin/python"
    [[ -x "${py}" ]] || py="python3"
    exec "${py}" "${APP_ROOT}/scripts/lc_preflight.py" --mode doctor "$@"
}

cmd_network() {
    require_root network
    local py="${APP_ROOT}/.venv/bin/python"
    [[ -x "${py}" ]] || py="python3"
    exec "${py}" "${APP_ROOT}/scripts/lc_network.py" "$@"
}

cmd_keys() {
    require_root keys
    local py="${APP_ROOT}/.venv/bin/python"
    [[ -x "${py}" ]] || py="python3"
    if [[ $# -eq 0 ]]; then
        exec "${py}" "${APP_ROOT}/scripts/lc-usb-key.py" manager
    fi
    case "$1" in
        add) shift; set -- enroll --interactive "$@" ;;
        remove) shift; set -- remove-key "$@" ;;
        usb) shift; set -- usb-list "$@" ;;
    esac
    exec "${py}" "${APP_ROOT}/scripts/lc-usb-key.py" "$@"
}

cmd_uninstall() {
    require_root uninstall
    local purge=0
    [[ "${1:-}" == "--purge" ]] && purge=1

    case "$(install_channel)" in
        deb)
            echo "This installation is managed by apt — remove it with the system package manager:" >&2
            echo "  sudo apt remove local-chat    # keeps data and configuration" >&2
            echo "  sudo apt purge local-chat     # also removes the configuration; data stays" >&2
            exit 1
            ;;
        rpm)
            echo "This installation is managed by dnf — remove it with the system package manager:" >&2
            echo "  sudo dnf remove local-chat" >&2
            exit 1
            ;;
        pacman)
            echo "This installation is managed by pacman — remove it with the system package manager:" >&2
            echo "  sudo pacman -R local-chat" >&2
            exit 1
            ;;
    esac

    echo "Removing Local Chat Server from ${APP_ROOT}"
    if [[ "${purge}" != "1" ]]; then
        echo "Data (${APP_ROOT}/data) will be kept."
    fi
    read -r -p "Are you sure? Type yes: " answer
    [[ "${answer}" == "yes" ]] || { echo "Cancelled"; exit 0; }

    # Stop the optional network/portal units before removing their files. The
    # network helper also removes the NM profile/dhcpcd block and firewall
    # rules it owns.
    local py="${APP_ROOT}/.venv/bin/python"
    [[ -x "${py}" ]] || py="python3"
    if [[ -f "${APP_ROOT}/scripts/lc_network.py" ]]; then
        "${py}" "${APP_ROOT}/scripts/lc_network.py" remove >/dev/null 2>&1 || true
    fi
    if systemd_ok; then
        systemctl stop "${SERVICE_NAME}" 2>/dev/null || true
        systemctl disable "${SERVICE_NAME}" 2>/dev/null || true
        systemctl stop 'lc-usb-key@*' 2>/dev/null || true
        systemctl disable --now local-chat-backup.timer 2>/dev/null || true
        systemctl disable --now lc-captive-portal.service 2>/dev/null || true
        systemctl disable --now lc-hub-dnsmasq.service 2>/dev/null || true
        systemctl disable --now lc-hub-hostapd.service 2>/dev/null || true
        systemctl disable --now lc-hub-firewall.service 2>/dev/null || true
    fi
    rm -f "/etc/systemd/system/${SERVICE_NAME}.service"
    rm -f /etc/systemd/system/local-chat-backup.service \
        /etc/systemd/system/local-chat-backup.timer \
        /etc/systemd/system/lc-captive-portal.service \
        /etc/systemd/system/lc-hub-dnsmasq.service \
        /etc/systemd/system/lc-hub-hostapd.service \
        /etc/systemd/system/lc-hub-firewall.service
    rm -f /usr/local/bin/lc
    # The USB root-key gate is code-owned: leaving its unit/rule/symlink behind
    # after the application is removed creates a dangling management surface.
    rm -f /usr/local/sbin/lc-operator /usr/local/sbin/lc-usb-key
    rm -f /etc/udev/rules.d/70-lc-usb-key.rules
    rm -f /etc/systemd/system/lc-usb-key@.service
    systemctl daemon-reload 2>/dev/null || true
    if command -v udevadm >/dev/null 2>&1; then
        udevadm control --reload-rules 2>/dev/null || true
    fi

    if [[ "${purge}" == "1" ]]; then
        # Earlier non-purge uninstalls leave full copies of data + app.env in
        # /opt/local-chat-server.removed-*. A later --purge must remove them too.
        local old
        for old in "${APP_ROOT}".removed-*; do
            [[ -e "${old}" ]] || continue
            rm -rf "${old}"
        done
        rm -rf "${APP_ROOT}"
        rm -rf /etc/lc-root-key /etc/lc-hub
        rm -f /etc/sysctl.d/99-lc-hub.conf "${INSTALL_LOG}"
        if id -u "${APP_USER}" >/dev/null 2>&1; then
            userdel "${APP_USER}" 2>/dev/null || true
        fi
        if getent group "${APP_GROUP}" >/dev/null 2>&1; then
            groupdel "${APP_GROUP}" 2>/dev/null || true
        fi
        echo "Removed completely (data, settings, service account and USB gate state included)."
    else
        mv "${APP_ROOT}" "${APP_ROOT}.removed-$(date +%Y%m%d-%H%M%S)"
        echo "Code removed; data kept in ${APP_ROOT}.removed-*"
    fi
}

usage() {
    cat <<'EOF'
lc — Local Chat Server management (v0.1)

Usage:
  lc <command> [arguments]

Commands:
  status                  Show the server state: version, service, port, /health.
  version                 Print the installed server version.
  start                   Start the server service now. (sudo)
  stop                    Stop the server service now. (sudo)
  setup [--preseed FILE]  Run the setup wizard: administrator, Wi-Fi AP, port,
                          registration mode, autostart. (sudo)
                            --preseed FILE  read the answers from a KEY=VALUE
                                            file instead of asking questions
  update                  Download and install the newest release from GitHub;
                          data/ and config/app.env are kept. (sudo)
                          Package installs (deb/rpm/pacman) are updated with
                          apt/dnf/pacman instead — the command explains how.
  backup                  Archive data/ and config/app.env into
                          data/backups/lc-backup-<timestamp>.tar.gz. (sudo)
  export [FILE]           Bundle data/ + config/app.env for moving to another
                          server (default: data/backups/lc-export-<stamp>.tar.gz;
                          a .sha256 is written next to the archive). (sudo)
  import FILE [--yes]     Replace this server's data with an export file
                          (checks the .sha256 if present; exports the current
                          data to /var/backups first when it is not empty). (sudo)
  logs                    Show the install log and the last 100 service log lines.
  doctor                  Read-only environment/install diagnostics. (sudo)
                          --json  machine-readable report
  network [apply|remove|status]
                          Manage the LC-Hub access point and captive network. (sudo)
  keys                    Open the root SSH key manager (USB physical-key gate). (sudo)
  uninstall               Stop and remove the server code; data is kept. (sudo)
  uninstall --purge       Also delete data and settings — irreversible. (sudo)
                          Package installs are removed with apt/dnf/pacman.
  help                    Show this help (same as -h / --help).

Examples:
  sudo lc update          update from the newest GitHub release
  sudo lc setup           change the Wi-Fi AP, admin password, registration mode
  lc status               quick check that the server is alive
  sudo lc export /tmp/lc-export.tar.gz   bundle the data for another server
  sudo lc import /tmp/lc-export.tar.gz   restore that data on this server
  sudo lc uninstall --purge   remove the server completely, data included

Documentation: docs/INSTALL.md in the release archive.
EOF
}

case "${1:-}" in
    status) cmd_status ;;
    setup) shift; cmd_setup "$@" ;;
    start) cmd_start ;;
    stop) cmd_stop ;;
    update) cmd_update ;;
    backup) cmd_backup ;;
    export) shift; cmd_export "$@" ;;
    import) shift; cmd_import "$@" ;;
    logs) cmd_logs ;;
    doctor) shift; cmd_doctor "$@" ;;
    network) shift; cmd_network "$@" ;;
    keys) shift; cmd_keys "$@" ;;
    uninstall) cmd_uninstall "${2:-}" ;;
    version) cmd_version ;;
    -h|--help|help|"") usage ;;
    *) echo "unknown command: ${1:-}" >&2; usage; exit 2 ;;
esac
