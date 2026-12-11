#!/usr/bin/env bash
# ==============================================================================
# gWorker Installer — Shared Utilities & Config Loader
# ==============================================================================

# Guard against double-sourcing
[[ -n "${_GWORKER_COMMON_LOADED:-}" ]] && return 0
_GWORKER_COMMON_LOADED=1

# ANSI colors (disabled automatically if stdout is not a tty)
if [[ -t 1 ]]; then
    C_RESET=$'\033[0m'
    C_BOLD=$'\033[1m'
    C_DIM=$'\033[2m'
    C_BLUE=$'\033[38;5;39m'
    C_GREEN=$'\033[38;5;42m'
    C_YELLOW=$'\033[38;5;220m'
    C_RED=$'\033[38;5;196m'
else
    C_RESET="" C_BOLD="" C_DIM="" C_BLUE="" C_GREEN="" C_YELLOW="" C_RED=""
fi

info()    { printf '%s[INFO]%s %s\n' "${C_BLUE}${C_BOLD}" "${C_RESET}" "$*"; }
ok()      { printf '%s[ OK ]%s %s\n' "${C_GREEN}${C_BOLD}" "${C_RESET}" "$*"; }
warn()    { printf '%s[WARN]%s %s\n' "${C_YELLOW}${C_BOLD}" "${C_RESET}" "$*" >&2; }
err()     { printf '%s[ERR ]%s %s\n' "${C_RED}${C_BOLD}" "${C_RESET}" "$*" >&2; }
die()     { err "$*"; exit 1; }

section() {
    printf '\n%s==============================================================================%s\n' "${C_BLUE}${C_BOLD}" "${C_RESET}"
    printf '%s  %s%s\n' "${C_BOLD}" "$*" "${C_RESET}"
    printf '%s==============================================================================%s\n' "${C_BLUE}${C_BOLD}" "${C_RESET}"
}

install_err_trap() {
    trap 'err "Command failed at ${BASH_SOURCE[0]}:${LINENO}: ${BASH_COMMAND}"' ERR
}

# Load gworker.conf safely (handles CRLF from Windows editors)
load_config() {
    local cfg_file="$1"
    [[ -f "$cfg_file" ]] || die "Configuration file not found: $cfg_file"

    local sanitized
    sanitized="$(mktemp /tmp/gworker.conf.XXXXXX)"
    tr -d '\r' < "$cfg_file" > "$sanitized"
    # shellcheck disable=SC1090
    source "$sanitized"
    rm -f "$sanitized"

    # Apply safe defaults for optional keys
    : "${HOSTNAME:=gworker}"
    : "${USERNAME:=gworker}"
    : "${PASSWORD:=}"
    : "${ROOT_PASSWORD:=}"
    : "${TIMEZONE:=Europe/Berlin}"
    : "${LOCALE:=en_US.UTF-8}"
    : "${EXTRA_LOCALES:=de_DE.UTF-8}"
    : "${KEYMAP:=de-latin1}"
    : "${TARGET_DISK:=auto}"
    : "${ROOT_SIZE_GB:=100}"
    : "${HOME_FS:=ext4}"
    : "${PRESERVE_HOME:=false}"
    : "${ENABLE_LUKS:=false}"
    : "${GPU_VENDOR:=auto}"
    : "${MIRROR_COUNTRIES:=}"
    : "${USE_USB_CACHE:=true}"
    : "${INSTALL_LOCAL_LLM:=false}"
    : "${INSTALL_ANTIGRAVITY_CLI:=true}"
    : "${INSTALL_DOCKER:=true}"
    : "${INSTALL_PORTAINER:=true}"
    : "${PORTAINER_USER:=}"
    : "${PORTAINER_PASSWORD:=}"
    : "${INSTALL_ANDROID_DEPS:=true}"
    : "${INSTALL_BLENDER:=false}"
    : "${INSTALL_BLENDER_MCP:=true}"
    : "${WIFI_SSID:=}"
    : "${WIFI_PASSWORD:=}"
    : "${KDE_THEME:=breeze-dark}"
    : "${KDE_LAYOUT:=gworker}"
    : "${INSTALL_GOOGLE_CHROME:=true}"
    : "${INSTALL_GEMINI_APP:=true}"
    : "${INSTALL_PORTAINER_APP:=true}"
    : "${ENABLE_HEADLESS_RDP:=true}"
    : "${HEADLESS_AUTOLOCK:=true}"
    : "${DISABLE_AUTO_SUSPEND:=auto}"
    : "${FORCE_HEADLESS_DISPLAY:=false}"
    : "${HEADLESS_RESOLUTION:=1920x1080@60}"
    : "${RDP_PORT:=3389}"
    : "${SSH_AUTHORIZED_KEY:=}"
    : "${SSH_PASSWORD_AUTH:=yes}"
    : "${ENABLE_XCHANGE_SHARE:=true}"
    : "${XCHANGE_SHARE_MODE:=auth}"
    : "${INSTALL_APPIMA:=true}"
    : "${APPIMA_REPO:=https://github.com/hagdervriese/appima}"
    : "${APPIMA_CHECK_INTERVAL:=daily}"
    : "${AUTO_UPDATE_SCHEDULE:=weekly}"
    : "${JANITOR_WATCHER_INTERVAL:=weekly}"
    : "${AUTO_REBOOT_SECONDS:=0}"

    # Basic validation
    [[ "$HOSTNAME" =~ ^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$ ]] \
        || die "Invalid HOSTNAME in gworker.conf: '$HOSTNAME'"
    [[ "$USERNAME" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] \
        || die "Invalid USERNAME in gworker.conf: '$USERNAME'"
    [[ -n "$PASSWORD" ]] \
        || die "PASSWORD must be set in gworker.conf"
    [[ "$ROOT_SIZE_GB" =~ ^[0-9]+$ ]] && (( ROOT_SIZE_GB >= 20 )) \
        || die "ROOT_SIZE_GB must be an integer >= 20 (got: '$ROOT_SIZE_GB')"
    [[ "$HOME_FS" == "ext4" || "$HOME_FS" == "btrfs" ]] \
        || die "HOME_FS must be 'ext4' or 'btrfs' (got: '$HOME_FS')"
    [[ "$KDE_THEME" == "breeze-dark" || "$KDE_THEME" == "breeze-light" ]] \
        || die "KDE_THEME must be 'breeze-dark' or 'breeze-light' (got: '$KDE_THEME')"
    if [[ -n "$PORTAINER_PASSWORD" && "${#PORTAINER_PASSWORD}" -lt 12 ]]; then
        die "PORTAINER_PASSWORD must be at least 12 characters long (Portainer requirement; got ${#PORTAINER_PASSWORD})."
    fi
    [[ "$ENABLE_LUKS" == "false" ]] \
        || warn "ENABLE_LUKS=true is currently reserved for future laptop builds; proceeding without LUKS for headless boot."
}

# Read package names from packages.txt into an array named by $2
read_package_list() {
    local pkg_file="$1"
    local -n _out_arr="$2"
    [[ -f "$pkg_file" ]] || die "Package list not found: $pkg_file"

    local line
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%%#*}"
        line="${line//$'\r'/}"
        line="$(printf '%s' "$line" | xargs)"
        [[ -n "$line" ]] && _out_arr+=("$line")
    done < "$pkg_file"
}
