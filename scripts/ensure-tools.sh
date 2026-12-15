#!/usr/bin/env bash
# Install shellcheck and gitleaks in a pod that was built without them (health.sh warns when they are missing). A new pod image has both
# already (docker/pod/Dockerfile), so this does nothing there. The gitleaks version and the sha256 values come from the Dockerfile, so
# there is one place to change them. Needs sudo and internet; on a host without either it says so and leaves the tools alone.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"   # -P: the real folder, also when called through a symlink
DOCKERFILE="$ROOT/docker/pod/Dockerfile"
SUDO=""
[[ "$(id -u)" -eq 0 ]] || SUDO="sudo -n"

dockerfile_arg() { grep -m1 "^ARG $1=" "$DOCKERFILE" | cut -d= -f2-; }

install_shellcheck() {
    command -v shellcheck >/dev/null 2>&1 && { echo "shellcheck already installed"; return 0; }
    command -v apt-get >/dev/null 2>&1 || { echo "shellcheck: no apt-get here, skipped" >&2; return 1; }
    $SUDO apt-get update -qq >/dev/null 2>&1 || true
    $SUDO apt-get install -y --no-install-recommends shellcheck >/dev/null 2>&1 \
        || { echo "shellcheck: apt-get install failed (sudo and internet needed)" >&2; return 1; }
    echo "shellcheck installed"
}

install_gitleaks() {
    command -v gitleaks >/dev/null 2>&1 && { echo "gitleaks already installed"; return 0; }
    [[ -f "$DOCKERFILE" ]] || { echo "gitleaks: $DOCKERFILE not found, skipped" >&2; return 1; }
    local version sha garch tmp
    version="$(dockerfile_arg GITLEAKS_VERSION)"
    case "$(uname -m)" in
        x86_64)         garch=x64;   sha="$(dockerfile_arg GITLEAKS_SHA256_AMD64)" ;;
        aarch64|arm64)  garch=arm64; sha="$(dockerfile_arg GITLEAKS_SHA256_ARM64)" ;;
        *) echo "gitleaks: unsupported architecture $(uname -m)" >&2; return 1 ;;
    esac
    [[ -n "$version" && -n "$sha" ]] || { echo "gitleaks: version or checksum missing in the Dockerfile" >&2; return 1; }
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' RETURN
    curl -fsSL --retry 3 --retry-delay 2 -o "$tmp/gitleaks.tgz" \
        "https://github.com/gitleaks/gitleaks/releases/download/v${version}/gitleaks_${version}_linux_${garch}.tar.gz" \
        || { echo "gitleaks: download failed (internet needed)" >&2; return 1; }
    echo "${sha}  $tmp/gitleaks.tgz" | sha256sum -c - >/dev/null 2>&1 \
        || { echo "gitleaks: checksum mismatch, not installed" >&2; return 1; }
    if ! { tar -xzf "$tmp/gitleaks.tgz" -C "$tmp" gitleaks && $SUDO install -m 755 "$tmp/gitleaks" /usr/local/bin/gitleaks; }; then
        echo "gitleaks: install failed (sudo needed)" >&2
        return 1
    fi
    echo "gitleaks ${version} installed"
}

rc=0
install_shellcheck || rc=1
install_gitleaks || rc=1
exit "$rc"
