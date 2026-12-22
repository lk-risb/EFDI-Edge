#!/usr/bin/env bash
# NetBird for the installers (sourced by install.sh in EFDI-Gateway and EFDI-Edge; identical in both, see tools/shared-files.txt).
#   nb_join <peer name>   install NetBird, join with $NETBIRD_SETUP_KEY (and $NETBIRD_MGMT_URL when set), prove the machine is that peer.
# The setup key is a secret from the NetBird dashboard: the caller asks for it (hidden) or takes it from the environment; it is never printed
# or stored here. A peer that is already connected under the right name is left alone. A peer that is connected under another name is NOT
# touched (its identity may be in use): the function says how to reset it and returns 1.
# Tests: tests/test_netbird_join.sh via tests/test_netbird_join.py (stub `netbird`, `ip`, `sudo`).

NB_KEY_SHA256=6bd434c07e7c3a71211de79ca287e93b45deadedc4b74f1a2e83e11abe6e0bf5

nb_iface() { echo "${EFDI_NETBIRD_IFACE:-wt0}"; }
nb_ip()    { ip -4 -o addr show "$(nb_iface)" 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -1; }

# 0 when management is connected and the FQDN starts with the peer name.
nb_identity_ok() {
    local want out; want="$(printf %s "$1" | tr '[:upper:]' '[:lower:]')"
    out="$(sudo netbird status 2>/dev/null)" || return 1
    printf %s "$out" | grep -qiE '^[[:space:]]*Management:[[:space:]]*Connected' || return 1
    printf %s "$out" | tr '[:upper:]' '[:lower:]' | grep -qE "^[[:space:]]*fqdn:[[:space:]]*${want}([.[:space:]]|\$)"
}

nb_install() {
    command -v netbird >/dev/null 2>&1 && return 0
    case "${PKG_MGR:-}" in
        apt)   # the signed apt repository, not a piped script; only with the key we know (EFE37DF047DF7CCDF1FC54FA83F79AD029778355)
            local key rc=0
            key=$(mktemp) || return 1
            curl -fsSL --retry 3 --retry-delay 2 https://pkgs.netbird.io/debian/public.key -o "$key" || rc=1
            if [ "$rc" -eq 0 ] && ! echo "$NB_KEY_SHA256  $key" | sha256sum -c --status; then
                echo "The NetBird package key is not the one these scripts know: nothing was installed. Check it at netbird.io before you change NB_KEY_SHA256." >&2; rc=1
            fi
            [ "$rc" -ne 0 ] || sudo install -D -m 0644 "$key" /usr/share/keyrings/netbird-archive-keyring.asc || rc=1
            rm -f -- "$key"
            [ "$rc" -eq 0 ] || return 1
            echo "deb [signed-by=/usr/share/keyrings/netbird-archive-keyring.asc] https://pkgs.netbird.io/debian stable main" | sudo tee /etc/apt/sources.list.d/netbird.list >/dev/null
            sudo apt-get update -qq && sudo apt-get install -y -qq netbird ;;
        *)     echo "Install the netbird package with this system's package manager, then run this again." >&2; return 1 ;;
    esac
}

nb_join() {
    local name="$1" args
    [ -n "$name" ] || { echo "nb_join: a peer name is required" >&2; return 2; }
    nb_install || { echo "NetBird could not be installed" >&2; return 1; }
    if [ -n "$(nb_ip)" ]; then
        if nb_identity_ok "$name"; then echo "NetBird already connected as $name ($(nb_ip))"; return 0; fi
        echo "NetBird is connected, but not as '$name'. Its identity may be in use, so it is left alone." >&2
        echo "To enrol this machine as '$name': sudo netbird down; sudo rm /etc/netbird/config.json; run the installer again." >&2
        return 1
    fi
    [ -n "${NETBIRD_SETUP_KEY:-}" ] || { echo "NETBIRD_SETUP_KEY is empty" >&2; return 1; }
    # The key goes in a private file, never on the command line (any local user can read /proc/<pid>/cmdline).
    local key_file rc=0
    key_file=$(umask 077 && mktemp) || return 1
    printf '%s' "$NETBIRD_SETUP_KEY" > "$key_file"
    args=(up --hostname "$name" --setup-key-file "$key_file")
    [ -n "${NETBIRD_MGMT_URL:-}" ] && args+=(--management-url "$NETBIRD_MGMT_URL")
    sudo netbird "${args[@]}" >/dev/null || rc=$?
    rm -f -- "$key_file"
    [ "$rc" -eq 0 ] || { echo "NetBird join failed: check the setup key and management URL" >&2; return 1; }
    for _ in $(seq 1 "${NB_WAIT_TRIES:-24}"); do [ -n "$(nb_ip)" ] && break; sleep "${NB_WAIT_S:-5}"; done
    [ -n "$(nb_ip)" ] || { echo "NetBird joined but '$(nb_iface)' has no address; see: netbird status" >&2; return 1; }
    nb_identity_ok "$name" || { echo "NetBird is up but not as '$name' (check: netbird status)" >&2; return 1; }
    echo "NetBird connected as $name ($(nb_ip))"
}
