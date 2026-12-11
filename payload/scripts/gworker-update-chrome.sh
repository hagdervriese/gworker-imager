#!/usr/bin/env bash
# ==============================================================================
# gWorker — Install or Update Google Chrome Directly from Google (dl.google.com)
# ==============================================================================
# Downloads Google's official Linux .deb directly from dl.google.com (no AUR
# detour), wraps it as a native Arch pacman package via makepkg, and installs
# it cleanly with pacman -U so every file is tracked by pacman.
#
# Usage:
#   sudo gworker-update-chrome [--build-user <username>] [--if-needed] [--deb <file>]
# ==============================================================================
set -Eeuo pipefail

(( EUID == 0 )) || { echo "[ERR] Run as root (e.g. sudo gworker-update-chrome)." >&2; exit 1; }

BUILD_USER="${SUDO_USER:-}"
IF_NEEDED="false"
LOCAL_DEB=""
while (( $# > 0 )); do
    case "$1" in
        --build-user) BUILD_USER="${2:-}"; shift 2 ;;
        --if-needed)  IF_NEEDED="true"; shift ;;
        --deb)        LOCAL_DEB="${2:-}"; shift 2 ;;
        *)            shift ;;
    esac
done
if [[ -z "$BUILD_USER" || "$BUILD_USER" == "root" ]]; then
    BUILD_USER="$(awk -F: '$3 >= 1000 && $3 < 65534 {print $1; exit}' /etc/passwd)"
fi
[[ -n "$BUILD_USER" ]] || { echo "[ERR] Could not determine non-root build user." >&2; exit 1; }

# Fast version check when --if-needed is passed (avoids downloading .deb if current)
if [[ "$IF_NEEDED" == "true" ]] && pacman -Q google-chrome >/dev/null 2>&1; then
    INSTALLED_VER="$(pacman -Q google-chrome | awk '{print $2}' | cut -d- -f1)"
    REMOTE_VER="$(curl -fsSL --connect-timeout 5 --max-time 10 \
        "https://versionhistory.googleapis.com/v1/chrome/platforms/linux/channels/stable/versions?pageSize=1" \
        | jq -r '.versions[0].version // empty' 2>/dev/null || true)"
    if [[ -n "$REMOTE_VER" && "$INSTALLED_VER" == "$REMOTE_VER" ]]; then
        echo "[ OK ] Google Chrome is already up to date (${INSTALLED_VER})."
        exit 0
    fi
    [[ -n "$REMOTE_VER" ]] && echo "[INFO] Google Chrome update available: ${INSTALLED_VER} -> ${REMOTE_VER}"
fi

DEB_URL="https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb"
WORK_DIR="$(mktemp -d /tmp/gworker-chrome.XXXXXX)"
trap 'rm -rf "$WORK_DIR"' EXIT

if [[ -n "$LOCAL_DEB" && -s "$LOCAL_DEB" ]]; then
    echo "[INFO] Using cached Google Chrome .deb: ${LOCAL_DEB}"
    cp "$LOCAL_DEB" "${WORK_DIR}/google-chrome.deb"
else
    echo "[INFO] Downloading official Google Chrome directly from ${DEB_URL}..."
    curl -fL "$DEB_URL" -o "${WORK_DIR}/google-chrome.deb"
fi

# Inspect version directly from the .deb control archive using bsdtar
mkdir -p "${WORK_DIR}/inspect"
bsdtar -xf "${WORK_DIR}/google-chrome.deb" -C "${WORK_DIR}/inspect"
CONTROL_TAR="$(find "${WORK_DIR}/inspect" -maxdepth 1 -name 'control.tar.*' | head -n1)"
[[ -f "$CONTROL_TAR" ]] || { echo "[ERR] control.tar.* not found in Google Chrome .deb" >&2; exit 1; }

CONTROL_TEXT="$(bsdtar -xOf "$CONTROL_TAR" ./control 2>/dev/null || bsdtar -xOf "$CONTROL_TAR" control 2>/dev/null || true)"
CHROME_VER="$(printf '%s\n' "$CONTROL_TEXT" | awk -F': ' '/^Version:/ {print $2; exit}')"
# Arch pkgver cannot contain hyphens
PKGVER="${CHROME_VER%%-*}"
[[ -n "$PKGVER" ]] || PKGVER="$(date '+%Y.%m.%d')"

echo "[INFO] Packaging Google Chrome ${PKGVER} as a native Arch package..."
cat > "${WORK_DIR}/PKGBUILD" <<EOF
pkgname=google-chrome
pkgver=${PKGVER}
pkgrel=1
pkgdesc="The popular web browser by Google (Stable Channel, direct from dl.google.com)"
arch=('x86_64')
url="https://www.google.com/chrome"
license=('custom:chrome')
depends=('alsa-lib' 'gtk3' 'libcups' 'libxss' 'libxtst' 'nss' 'ttf-liberation' 'xdg-utils')
options=('!emptydirs' '!strip')
source=('local://google-chrome.deb')
sha256sums=('SKIP')

package() {
    bsdtar -xf "\${srcdir}/data.tar.xz" -C "\${pkgdir}/" 2>/dev/null || \
        bsdtar -xf "\${srcdir}/data.tar.zst" -C "\${pkgdir}/"

    # Install icons into hicolor theme
    for size in 16 24 32 48 64 128 256; do
        icon="\${pkgdir}/opt/google/chrome/product_logo_\${size}.png"
        if [[ -f "\$icon" ]]; then
            install -Dm644 "\$icon" "\${pkgdir}/usr/share/icons/hicolor/\${size}x\${size}/apps/google-chrome.png"
        fi
    done

    # Clean Debian-specific cron/menu artifacts
    rm -rf "\${pkgdir}/etc/cron.daily" "\${pkgdir}/usr/share/menu"
}
EOF

chown -R "${BUILD_USER}:${BUILD_USER}" "$WORK_DIR"

# Build fast uncompressed package (.pkg.tar) and install with pacman
su - "$BUILD_USER" -c "cd '${WORK_DIR}' && PKGEXT='.pkg.tar' makepkg -f --noconfirm --nodeps"

PKG_FILE="$(find "$WORK_DIR" -maxdepth 1 -name 'google-chrome-*.pkg.tar*' | head -n1)"
[[ -f "$PKG_FILE" ]] || { echo "[ERR] Built Google Chrome package not found." >&2; exit 1; }

pacman -U --noconfirm "$PKG_FILE"
echo "[ OK ] Google Chrome ${PKGVER} installed and tracked by pacman."
