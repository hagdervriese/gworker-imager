#!/usr/bin/env bash
# ==============================================================================
# gWorker — Main Unattended Arch Linux Installer (Phase 1: Live Environment)
# ==============================================================================
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

# shellcheck source=lib/common.sh
source "${SCRIPT_DIR}/lib/common.sh"
# shellcheck source=lib/network.sh
source "${SCRIPT_DIR}/lib/network.sh"
# shellcheck source=lib/hardware.sh
source "${SCRIPT_DIR}/lib/hardware.sh"
# shellcheck source=lib/disk.sh
source "${SCRIPT_DIR}/lib/disk.sh"
# shellcheck source=lib/cache.sh
source "${SCRIPT_DIR}/lib/cache.sh"

install_err_trap
trap 'cleanup_usb_cache' EXIT

# Ensure running as root on UEFI x86_64
(( EUID == 0 )) || die "install.sh must be run as root."
[[ -d /sys/firmware/efi/efivars ]] || die "gWorker requires UEFI boot mode (EFI variables not found)."

# Setup persistent logging on the writable USB partition
LOG_DIR="${SCRIPT_DIR}/logs"
LOG_FILE=""
if mkdir -p "$LOG_DIR" 2>/dev/null; then
    LOG_FILE="${LOG_DIR}/install-$(date '+%Y%m%d-%H%M%S').log"
    exec > >(tee -a "$LOG_FILE") 2>&1
fi

clear || true
section "gWorker Arch Linux Workstation Installer"
[[ -n "$LOG_FILE" ]] && info "Logging installation output to: ${LOG_FILE}"

# 1. Load configuration
load_config "${SCRIPT_DIR}/gworker.conf"
ok "Loaded configuration from ${SCRIPT_DIR}/gworker.conf"

# 1b. Apply configured keyboard layout & locale to the live installer environment
if [[ -n "${KEYMAP:-}" ]] && command -v loadkeys >/dev/null 2>&1; then
    if loadkeys "$KEYMAP" 2>/dev/null; then
        ok "Live console keyboard layout active: ${KEYMAP}"
    else
        warn "Could not load live console keymap '${KEYMAP}'; keeping default."
    fi
fi
if [[ -n "${LOCALE:-}" && "${LOCALE}" != en_US* ]]; then
    # Load a UTF-8 console font with European diacritics (ä, ö, ü, ß, etc.)
    if command -v setfont >/dev/null 2>&1; then
        setfont eurlatgr 2>/dev/null || setfont latarcyrheb-sun16 2>/dev/null || true
    fi
    # Enable configured live locale if available or quick-generate it in RAM
    loc_norm="$(printf '%s' "$LOCALE" | tr '[:upper:]' '[:lower:]' | tr -d '-')"
    if ! locale -a 2>/dev/null | tr '[:upper:]' '[:lower:]' | tr -d '-' | grep -qx "$loc_norm"; then
        if [[ -w /etc/locale.gen ]] && command -v locale-gen >/dev/null 2>&1; then
            loc_esc="${LOCALE//./\\.}"
            sed -i "s/^#\(${loc_esc}[[:space:]]\)/\1/" /etc/locale.gen 2>/dev/null || true
            locale-gen >/dev/null 2>&1 || true
        fi
    fi
    if locale -a 2>/dev/null | tr '[:upper:]' '[:lower:]' | tr -d '-' | grep -qx "$loc_norm"; then
        export LANG="${LOCALE}"
        export LC_ALL="${LOCALE}"
        ok "Live installer locale active: ${LOCALE}"
    fi
fi

# 2. Pre-flight: Network, Clock, Hardware, Disk, USB Cache (BEFORE touching any disk!)
ensure_network
detect_hardware
resolve_target_disk
init_usb_cache

# 3. Build complete fresh package list
declare -a ALL_PKGS=()
read_package_list "${SCRIPT_DIR}/packages.txt" ALL_PKGS
append_dynamic_packages ALL_PKGS

# 4. Single Confirmation Screen
section "Installation Summary — Review Before Proceeding"
printf '  %-20s : %s (%s, %s)\n' "Target Disk"       "$RESOLVED_DISK" "$RESOLVED_DISK_MODEL" "$RESOLVED_DISK_SIZE_HUMAN"
if [[ "$PRESERVE_HOME" == "true" ]]; then
    printf '  %-20s : %s\n' "Disk Mode" "REINSTALL OS ONLY (/boot + / wiped; /home PRESERVED)"
else
    printf '  %-20s : %s\n' "Disk Mode" "FRESH INSTALL (/boot 1G, / ${EFFECTIVE_ROOT_SIZE_GB}G Btrfs, /home remainder ${HOME_FS})"
fi
printf '  %-20s : %s (user: %s)\n' "Hostname / User"   "$HOSTNAME" "$USERNAME"
printf '  %-20s : %s | %s | %s\n' "Locale / Key / TZ" "$LOCALE" "$KEYMAP" "$TIMEZONE"
printf '  %-20s : CPU=%s | GPU=%s\n' "Hardware"       "$DETECTED_CPU_VENDOR" "$DETECTED_GPU_VENDOR"
printf '  %-20s : KDE Plasma 6 (%s, layout=%s) | Headless KRDP=%s (port %s)\n' "Desktop & RDP" "$KDE_THEME" "$KDE_LAYOUT" "$ENABLE_HEADLESS_RDP" "$RDP_PORT"
printf '  %-20s : Docker=%s | Portainer=%s | Chrome/Gemini=%s | LocalLLM=%s | AndroidDeps=%s | Blender=%s | appima=%s\n' \
    "Workstation Stack" "$INSTALL_DOCKER" "$INSTALL_PORTAINER" "$INSTALL_GEMINI_APP" "$INSTALL_LOCAL_LLM" "$INSTALL_ANDROID_DEPS" "$INSTALL_BLENDER" "$INSTALL_APPIMA"
printf '  %-20s : %s official Arch packages (USB cache: %s)\n' "Packages" "${#ALL_PKGS[@]}" "$USB_CACHE_ACTIVE"

printf '\n'
if [[ "$PRESERVE_HOME" == "true" ]]; then
    printf '%sWARNING: OS partitions (/boot and /) on %s (%s) will be WIPED (/home preserved).%s\n' \
        "${C_RED}${C_BOLD}" "$RESOLVED_DISK" "$RESOLVED_DISK_MODEL" "${C_RESET}"
else
    printf '%sWARNING: Your entire data on %s (%s, %s) will be WIPED.%s\n' \
        "${C_RED}${C_BOLD}" "$RESOLVED_DISK" "$RESOLVED_DISK_MODEL" "$RESOLVED_DISK_SIZE_HUMAN" "${C_RESET}"
fi

read -r -p "Continue with unattended installation? [y/N]: " CONFIRM
case "${CONFIRM,,}" in
    y|yes|j|ja)
        ok "Confirmed. Starting 100% unattended installation..."
        ;;
    *)
        warn "Installation aborted by user. No disk changes were made."
        exit 0
        ;;
esac

# ==============================================================================
# Everything below runs 100% unattended until completion
# ==============================================================================

# 5. Refresh mirrors & keyring (ensures old USB boot image trusts current Arch keys)
configure_mirrors
enable_pacman_usb_cache
section "Refreshing Arch Package Keyring"
pacman -Sy --noconfirm archlinux-keyring

# 6. Partition, format, and mount target disk
partition_and_mount_disk

# 7. Download & install fresh Arch base + KDE + workstation stack
section "Installing Fresh Arch Linux Packages (pacstrap)"
if [[ "$USB_PKG_BIND_ACTIVE" == "true" ]]; then
    pacstrap -K -c /mnt "${ALL_PKGS[@]}"
else
    pacstrap -K /mnt "${ALL_PKGS[@]}"
fi
ok "Base system and packages installed."
prune_pacman_usb_cache

# 8. Generate fstab
section "Generating /etc/fstab"
genfstab -U /mnt >> /mnt/etc/fstab
ok "Generated /mnt/etc/fstab."

# 9. Stage Phase 2 scripts, config & cached upstream apps into target system
section "Staging System Configuration & Entering arch-chroot"
STAGE_DIR="/mnt/root/gworker-stage"
mkdir -p "${STAGE_DIR}/scripts" "${STAGE_DIR}/offline-apps"

# Pre-fetch / reuse cached Chrome, appima, Antigravity & Android Studio on USB
sync_and_stage_cached_apps "${STAGE_DIR}" "${SCRIPT_DIR}/apps.txt"

# Copy config & sanitize CRLF
tr -d '\r' < "${SCRIPT_DIR}/gworker.conf" > "${STAGE_DIR}/gworker.conf"
chmod 600 "${STAGE_DIR}/gworker.conf"

# Pass detected hardware facts & cached app paths to Phase 2
cat > "${STAGE_DIR}/detected.env" <<EOF
DETECTED_CPU_VENDOR="${DETECTED_CPU_VENDOR}"
DETECTED_GPU_VENDOR="${DETECTED_GPU_VENDOR}"
DETECTED_DRM_CONNECTOR="${DETECTED_DRM_CONNECTOR}"
CACHED_CHROME_DEB="${CACHED_CHROME_DEB}"
EOF

cp "${SCRIPT_DIR}/chroot-setup.sh" "${STAGE_DIR}/chroot-setup.sh"
chmod +x "${STAGE_DIR}/chroot-setup.sh"
cp "${SCRIPT_DIR}/lib/common.sh" "${STAGE_DIR}/common.sh"
cp "${SCRIPT_DIR}/apps.txt" "${STAGE_DIR}/apps.txt"
cp -a "${SCRIPT_DIR}/scripts/." "${STAGE_DIR}/scripts/"
chmod +x "${STAGE_DIR}/scripts/"*.sh

# Optional custom wallpaper on USB partition
shopt -s nullglob
for wp in "${SCRIPT_DIR}"/wallpaper.{jpg,jpeg,png,webp}; do
    [[ -f "$wp" ]] || continue
    cp "$wp" "${STAGE_DIR}/$(basename "$wp")"
    break
done
# Optional offline AppImages / portable tarballs
for f in "${SCRIPT_DIR}/offline-apps/"*; do
    [[ -e "$f" ]] || continue
    [[ "$(basename "$f")" == ".gitkeep" ]] && continue
    cp -a "$f" "${STAGE_DIR}/offline-apps/"
done
shopt -u nullglob

# 10. Execute Phase 2 inside arch-chroot
arch-chroot /mnt /root/gworker-stage/chroot-setup.sh

# 11. Remove temporary staging directory (including plaintext password copy)
rm -rf "${STAGE_DIR}"
cleanup_usb_cache

# 12. Cleanly stop lingering chroot helpers (e.g. gpg-agent) and unmount /mnt
section "Finalizing & Unmounting"
for proc_dir in /proc/[0-9]*; do
    [[ -L "${proc_dir}/root" ]] || continue
    if [[ "$(readlink "${proc_dir}/root" 2>/dev/null || true)" == "/mnt" ]]; then
        kill -TERM "${proc_dir##*/}" 2>/dev/null || true
    fi
done
sleep 1
sync
umount -R /mnt 2>/dev/null || umount -lR /mnt 2>/dev/null || true
sync
ok "gWorker installation complete!"

printf '\n%s==============================================================================%s\n' "${C_GREEN}${C_BOLD}" "${C_RESET}"
printf '%s  gWorker Workstation Successfully Installed!%s\n' "${C_GREEN}${C_BOLD}" "${C_RESET}"
printf '  Host: %s | User: %s | RDP Port: %s | SSH: 22\n' "$HOSTNAME" "$USERNAME" "$RDP_PORT"
if [[ -n "$LOG_FILE" ]]; then
    printf '  Install log saved on USB: %s\n' "$LOG_FILE"
fi
printf '%s==============================================================================%s\n\n' "${C_GREEN}${C_BOLD}" "${C_RESET}"

if [[ "${AUTO_REBOOT_SECONDS}" =~ ^[0-9]+$ ]] && (( AUTO_REBOOT_SECONDS > 0 )); then
    info "Remove the USB stick. Rebooting automatically in ${AUTO_REBOOT_SECONDS}s..."
    sleep "${AUTO_REBOOT_SECONDS}"
else
    read -r -p "Remove the gWorker USB stick and press [Enter] to reboot..."
fi

# Flush USB log & reboot cleanly without hanging on /run/gworker
sync
systemctl reboot -i 2>/dev/null || reboot -f
