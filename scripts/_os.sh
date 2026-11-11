# shellcheck shell=bash
# Host OS handling shared by update.sh (and identical in EFDI-Edge). Needs _spinner.sh (spin_start, spin_stop, warn, ok).
#
#   os_ensure_packages   install the system packages EFDI needs when they are MISSING; never upgrades anything (the one list below)
#   os_patch             apt update + upgrade; a failure is a warning, never a stop (the OS has its own track: unattended-upgrades,
#                        the Ansible gateway_base role, the fleet `os_update` command)
#   os_auto_security     turn on unattended security upgrades (no automatic reboot); idempotent
#   os_state             one line "pending=<n> reboot=<0|1>" for status reports
#
# Only apt hosts are handled; anything else is skipped with a warning.

# The system packages a release may need. A new need goes HERE (one list), so an existing host gets it on its next update.
EFDI_APT_PACKAGES="${EFDI_APT_PACKAGES:-git gettext-base openssl build-essential python3-dev python3-venv python3-pip shellcheck}"

_os_apt() {
    if [ "$(id -u)" -eq 0 ]; then echo "apt-get"; elif command -v sudo >/dev/null 2>&1; then echo "sudo apt-get"; else return 1; fi
}

os_ensure_packages() {
    command -v apt-get >/dev/null 2>&1 || { warn "apt-get not found: system packages are not checked (unsupported host OS)"; return 0; }
    local apt missing="" pkg
    apt="$(_os_apt)" || { warn "System package check needs root or sudo"; return 0; }
    for pkg in $EFDI_APT_PACKAGES; do
        dpkg -s "$pkg" >/dev/null 2>&1 || missing="$missing $pkg"
    done
    [ -n "$missing" ] || { ok "System packages present"; return 0; }
    local log; log="$(mktemp)"
    spin_start "Installing missing system packages:$missing"
    # shellcheck disable=SC2086
    if DEBIAN_FRONTEND=noninteractive $apt update >"$log" 2>&1 && DEBIAN_FRONTEND=noninteractive $apt install -y $missing >>"$log" 2>&1; then
        spin_stop "Installed:$missing"
    else
        spin_stop ""; tail -5 "$log"
        warn "Could not install:$missing (shellcheck is optional; the others may stop a later step)"
    fi
    rm -f "$log"
}

os_patch() {
    command -v apt-get >/dev/null 2>&1 || { warn "apt-get not found: OS patching skipped (unsupported host OS)"; return 0; }
    local apt log; apt="$(_os_apt)" || { warn "OS patching needs root or sudo"; return 1; }
    log="$(mktemp)"
    spin_start "Patching host OS packages (apt)"
    # shellcheck disable=SC2086
    if ! DEBIAN_FRONTEND=noninteractive $apt update >"$log" 2>&1 || ! DEBIAN_FRONTEND=noninteractive $apt upgrade -y >>"$log" 2>&1; then
        spin_stop ""; tail -8 "$log"; rm -f "$log"
        warn "OS patching failed (see above); the code update is not affected"
        return 1
    fi
    if grep -qE "^0 upgraded, 0 newly installed" "$log"; then spin_stop "Host OS packages already up to date"; else spin_stop "Host OS packages patched"; fi
    rm -f "$log"
    [ ! -f /var/run/reboot-required ] || warn "A package update needs a reboot (/var/run/reboot-required): reboot in your maintenance window"
    return 0
}

# Security origins only, no automatic reboot, daily. Written to a file of our own so a distro upgrade of the stock files does not undo it.
os_auto_security() {
    command -v apt-get >/dev/null 2>&1 || return 0
    local apt; apt="$(_os_apt)" || return 0
    dpkg -s unattended-upgrades >/dev/null 2>&1 || DEBIAN_FRONTEND=noninteractive $apt install -y unattended-upgrades >/dev/null 2>&1 || { warn "unattended-upgrades could not be installed"; return 1; }
    local sudo=""; [ "$(id -u)" -eq 0 ] || sudo="sudo"
    $sudo tee /etc/apt/apt.conf.d/52efdi-unattended >/dev/null <<'CONF'
// Managed by EFDI (scripts/_os.sh): security updates only, never reboots by itself.
Unattended-Upgrade::Origins-Pattern {
    "origin=Debian,codename=${distro_codename},label=Debian-Security";
    "origin=Debian,codename=${distro_codename}-security,label=Debian-Security";
};
Unattended-Upgrade::Automatic-Reboot "false";
Unattended-Upgrade::Remove-Unused-Dependencies "false";
CONF
    $sudo tee /etc/apt/apt.conf.d/20auto-upgrades >/dev/null <<'CONF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
CONF
    ok "Unattended security upgrades on (no automatic reboot)"
}

os_state() {
    local pending=0 reboot=0
    command -v apt-get >/dev/null 2>&1 && pending="$(apt-get -s upgrade 2>/dev/null | grep -c '^Inst ' || true)"
    [ ! -f /var/run/reboot-required ] || reboot=1
    echo "pending=$pending reboot=$reboot"
}
