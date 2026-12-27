#!/usr/bin/env bash
# ==============================================================================
# gWorker — System Configuration Script (Phase 2: Inside arch-chroot /mnt)
# ==============================================================================
set -Eeuo pipefail

STAGE_DIR="/root/gworker-stage"
# shellcheck source=/dev/null
source "${STAGE_DIR}/common.sh"
# shellcheck source=/dev/null
source "${STAGE_DIR}/detected.env"

install_err_trap
load_config "${STAGE_DIR}/gworker.conf"

# --- 1. Timezone, Clock, Locale, Keymap, Hostname -----------------------------
section "Chroot: Localization & Hostname"
ln -sf "/usr/share/zoneinfo/${TIMEZONE}" /etc/localtime
hwclock --systohc

# Enable configured locale, en_US.UTF-8 fallback, and all EXTRA_LOCALES
ALL_LOCALES="${LOCALE} en_US.UTF-8 ${EXTRA_LOCALES//,/ }"
for loc in $ALL_LOCALES; do
    [[ -n "$loc" ]] || continue
    loc_esc="${loc//./\\.}"
    sed -i "s/^#\(${loc_esc}[[:space:]]\)/\1/" /etc/locale.gen
done
locale-gen
printf 'LANG=%s\n' "$LOCALE" > /etc/locale.conf
printf 'KEYMAP=%s\n' "$KEYMAP" > /etc/vconsole.conf

printf '%s\n' "$HOSTNAME" > /etc/hostname
cat > /etc/hosts <<EOF
127.0.0.1   localhost
::1         localhost
127.0.1.1   ${HOSTNAME}.localdomain ${HOSTNAME}
EOF
ok "Localization configured (${LOCALE}, ${KEYMAP}, ${TIMEZONE}, ${HOSTNAME})."

# --- 2. Users, Groups & Sudo --------------------------------------------------
section "Chroot: User Accounts & Sudo"

USER_GROUPS="wheel,video,input,audio,storage,network"
[[ "${INSTALL_DOCKER}" == "true" ]] && USER_GROUPS="${USER_GROUPS},docker"
[[ "${INSTALL_ANDROID_DEPS}" == "true" ]] && USER_GROUPS="${USER_GROUPS},kvm,libvirt"

if id -u "$USERNAME" >/dev/null 2>&1; then
    usermod -aG "$USER_GROUPS" "$USERNAME"
else
    if [[ -d "/home/${USERNAME}" ]]; then
        # Existing /home preserved via PRESERVE_HOME=true
        useradd -M -d "/home/${USERNAME}" -s /bin/bash -G "$USER_GROUPS" "$USERNAME"
        chown "${USERNAME}:${USERNAME}" "/home/${USERNAME}"
    else
        useradd -m -s /bin/bash -G "$USER_GROUPS" "$USERNAME"
    fi
fi

# Set user password (supports SHA-512 hash starting with $6$ or plaintext)
if [[ "$PASSWORD" == \$*\$* ]]; then
    printf '%s:%s\n' "$USERNAME" "$PASSWORD" | chpasswd -e
else
    printf '%s:%s\n' "$USERNAME" "$PASSWORD" | chpasswd
fi

# Root password or lock
if [[ -n "$ROOT_PASSWORD" ]]; then
    if [[ "$ROOT_PASSWORD" == \$*\$* ]]; then
        printf 'root:%s\n' "$ROOT_PASSWORD" | chpasswd -e
    else
        printf 'root:%s\n' "$ROOT_PASSWORD" | chpasswd
    fi
else
    passwd -l root >/dev/null 2>&1 || true
fi

# Sudo for wheel group
cat > /etc/sudoers.d/10-gworker-wheel <<'EOF'
%wheel ALL=(ALL:ALL) ALL
EOF
chmod 440 /etc/sudoers.d/10-gworker-wheel

# Ensure ~/Apps and ~/.local/bin exist with clean ownership & PATH inclusion
mkdir -p "/home/${USERNAME}/Apps" "/home/${USERNAME}/.local/bin"
chown -R "${USERNAME}:${USERNAME}" "/home/${USERNAME}/Apps" "/home/${USERNAME}/.local"
cat > /etc/profile.d/gworker-local-bin.sh <<'EOF'
case ":${PATH}:" in
    *":${HOME}/.local/bin:"*) ;;
    *) export PATH="${HOME}/.local/bin:${PATH}" ;;
esac
EOF
chmod 644 /etc/profile.d/gworker-local-bin.sh
ok "User '${USERNAME}' configured (groups: ${USER_GROUPS})."

# --- 3. SSH & Firewall (UFW) --------------------------------------------------
section "Chroot: OpenSSH & Firewall"

if [[ -n "${SSH_AUTHORIZED_KEY}" ]]; then
    mkdir -p "/home/${USERNAME}/.ssh"
    printf '%s\n' "${SSH_AUTHORIZED_KEY}" >> "/home/${USERNAME}/.ssh/authorized_keys"
    sort -u -o "/home/${USERNAME}/.ssh/authorized_keys" "/home/${USERNAME}/.ssh/authorized_keys"
    chmod 700 "/home/${USERNAME}/.ssh"
    chmod 600 "/home/${USERNAME}/.ssh/authorized_keys"
    chown -R "${USERNAME}:${USERNAME}" "/home/${USERNAME}/.ssh"
fi

mkdir -p /etc/ssh/sshd_config.d
cat > /etc/ssh/sshd_config.d/10-gworker.conf <<EOF
PermitRootLogin no
PasswordAuthentication ${SSH_PASSWORD_AUTH}
PubkeyAuthentication yes
EOF

# Configure UFW rules offline (applied on first boot when ufw.service starts)
ufw --force reset >/dev/null 2>&1 || true
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw allow 22/tcp comment "SSH" >/dev/null
if [[ "${ENABLE_HEADLESS_RDP}" == "true" ]]; then
    ufw allow "${RDP_PORT}/tcp" comment "KDE KRDP" >/dev/null
fi
if [[ "${INSTALL_DOCKER}" == "true" && "${INSTALL_PORTAINER}" == "true" ]]; then
    ufw allow 9443/tcp comment "Portainer HTTPS" >/dev/null
    ufw allow 9000/tcp comment "Portainer HTTP" >/dev/null
fi
ufw --force enable >/dev/null 2>&1 || true
ok "SSH & UFW firewall rules configured."

# --- 3b. LAN File Exchange Share (~/xchange via Samba SMB3 + Avahi + WSDD) ----
if [[ "${ENABLE_XCHANGE_SHARE}" == "true" ]]; then
    section "Chroot: Configuring ~/xchange LAN Share (${XCHANGE_SHARE_MODE})"
    "${STAGE_DIR}/scripts/gworker-setup-xchange.sh" \
        --user "$USERNAME" \
        --mode "$XCHANGE_SHARE_MODE" \
        --password "$PASSWORD" \
        --chroot
fi

# --- 4. Persist Wi-Fi Credentials (if used during install) --------------------
if [[ -n "${WIFI_SSID}" ]]; then
    info "Persisting Wi-Fi profile '${WIFI_SSID}' for NetworkManager..."
    mkdir -p /etc/NetworkManager/system-connections
    NM_FILE="/etc/NetworkManager/system-connections/gworker-wifi.nmconnection"
    NM_UUID="$(cat /proc/sys/kernel/random/uuid)"
    cat > "$NM_FILE" <<EOF
[connection]
id=${WIFI_SSID}
uuid=${NM_UUID}
type=wifi
autoconnect=true

[wifi]
mode=infrastructure
ssid=${WIFI_SSID}

[ipv4]
method=auto

[ipv6]
method=auto
EOF
    if [[ -n "${WIFI_PASSWORD}" ]]; then
        cat >> "$NM_FILE" <<EOF

[wifi-security]
key-mgmt=wpa-psk
psk=${WIFI_PASSWORD}
EOF
    fi
    chmod 600 "$NM_FILE"
fi

# --- 5. Initramfs (mkinitcpio) ------------------------------------------------
section "Chroot: Generating Initramfs (mkinitcpio)"

MKINIT_MODULES="btrfs"
if [[ "${DETECTED_GPU_VENDOR}" == "nvidia" ]]; then
    MKINIT_MODULES="btrfs nvidia nvidia_modeset nvidia_uvm nvidia_drm"
fi
sed -i "s/^MODULES=(.*)/MODULES=(${MKINIT_MODULES})/" /etc/mkinitcpio.conf
mkinitcpio -P
ok "Initramfs generated (modules: ${MKINIT_MODULES})."

# --- 6. GRUB Bootloader + Snapper + grub-btrfs --------------------------------
section "Chroot: GRUB Bootloader & Snapper Rollbacks"

KERNEL_EXTRA_ARGS="quiet loglevel=3"
if [[ "${DETECTED_GPU_VENDOR}" == "nvidia" ]]; then
    KERNEL_EXTRA_ARGS="${KERNEL_EXTRA_ARGS} nvidia_drm.modeset=1 nvidia_drm.fbdev=1"
fi
if [[ "${ENABLE_HEADLESS_RDP}" == "true" && "${FORCE_HEADLESS_DISPLAY:-auto}" != "false" && -n "${DETECTED_DRM_CONNECTOR}" && -n "${HEADLESS_RESOLUTION}" ]]; then
    # Forces the primary desktop DRM display output active when monitor is powered off
    KERNEL_EXTRA_ARGS="${KERNEL_EXTRA_ARGS} video=${DETECTED_DRM_CONNECTOR}:${HEADLESS_RESOLUTION}D"
fi

sed -i "s|^GRUB_CMDLINE_LINUX_DEFAULT=.*|GRUB_CMDLINE_LINUX_DEFAULT=\"${KERNEL_EXTRA_ARGS}\"|" /etc/default/grub
sed -i 's/^GRUB_TIMEOUT=.*/GRUB_TIMEOUT=3/' /etc/default/grub

# Install GRUB to UEFI NVRAM + fallback removable path (boots on any motherboard)
grub-install --target=x86_64-efi --efi-directory=/boot --bootloader-id=gWorker --recheck || true
grub-install --target=x86_64-efi --efi-directory=/boot --bootloader-id=gWorker --removable --recheck

# Configure Snapper root profile against our pre-mounted @snapshots subvolume
mkdir -p /etc/snapper/configs /etc/conf.d
cp /usr/share/snapper/config-templates/default /etc/snapper/configs/root
sed -i 's|^SUBVOLUME=.*|SUBVOLUME="/"|' /etc/snapper/configs/root
sed -i 's|^ALLOW_GROUPS=.*|ALLOW_GROUPS="wheel"|' /etc/snapper/configs/root
sed -i 's|^TIMELINE_LIMIT_HOURLY=.*|TIMELINE_LIMIT_HOURLY="5"|' /etc/snapper/configs/root
sed -i 's|^TIMELINE_LIMIT_DAILY=.*|TIMELINE_LIMIT_DAILY="7"|' /etc/snapper/configs/root
sed -i 's|^TIMELINE_LIMIT_WEEKLY=.*|TIMELINE_LIMIT_WEEKLY="4"|' /etc/snapper/configs/root
sed -i 's|^TIMELINE_LIMIT_MONTHLY=.*|TIMELINE_LIMIT_MONTHLY="2"|' /etc/snapper/configs/root
sed -i 's|^TIMELINE_LIMIT_YEARLY=.*|TIMELINE_LIMIT_YEARLY="0"|' /etc/snapper/configs/root
sed -i 's|^NUMBER_LIMIT=.*|NUMBER_LIMIT="15"|' /etc/snapper/configs/root
sed -i 's|^NUMBER_LIMIT_IMPORTANT=.*|NUMBER_LIMIT_IMPORTANT="10"|' /etc/snapper/configs/root
printf 'SNAPPER_CONFIGS="root"\n' > /etc/conf.d/snapper
chmod 750 /.snapshots

grub-mkconfig -o /boot/grub/grub.cfg
ok "GRUB + Snapper + grub-btrfs configured."

# --- 7. SDDM & Headless Plasma 6 Wayland Configuration ------------------------
section "Chroot: SDDM & KDE Plasma 6 Setup"

mkdir -p /etc/sddm.conf.d
if [[ "${ENABLE_HEADLESS_RDP}" == "true" ]]; then
    cat > /etc/sddm.conf.d/10-gworker.conf <<EOF
[Autologin]
User=${USERNAME}
Session=plasma
Relogin=false

[Theme]
Current=breeze
EOF
    ok "SDDM configured for headless Plasma 6 Wayland auto-login (${USERNAME})."
else
    cat > /etc/sddm.conf.d/10-gworker.conf <<EOF
[Theme]
Current=breeze
EOF
fi

# Disable standby/sleep cleanly on desktops (no battery) so remote workstations
# stay reachable and KDE Start Menu hides Sleep; laptops keep normal standby.
IS_LAPTOP="false"
if compgen -G "/sys/class/power_supply/BAT*" >/dev/null 2>&1; then
    IS_LAPTOP="true"
fi
if [[ "${DISABLE_AUTO_SUSPEND}" == "true" || ( "${DISABLE_AUTO_SUSPEND}" == "auto" && "${IS_LAPTOP}" == "false" ) ]]; then
    mkdir -p /etc/systemd/sleep.conf.d
    cat > /etc/systemd/sleep.conf.d/10-gworker-no-sleep.conf <<'EOF'
[Sleep]
AllowSuspend=no
AllowHibernation=no
AllowSuspendThenHibernate=no
AllowHybridSleep=no
EOF
    ok "Disabled standby/sleep on desktop (systemd sleep.conf.d; laptops unaffected)."
fi

# --- 8. Install Unified Updater & Google Chrome (Direct from Google) ----------
cp "${STAGE_DIR}/scripts/gworker-update-chrome.sh" /usr/local/bin/gworker-update-chrome
cp "${STAGE_DIR}/scripts/gworker-update.sh" /usr/local/bin/gworker-update
chmod 755 /usr/local/bin/gworker-update-chrome /usr/local/bin/gworker-update

cat > /etc/systemd/system/gworker-update.service <<'EOF'
[Unit]
Description=gWorker Unified System & Workstation Update
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/gworker-update --unattended
Nice=15
IOSchedulingClass=idle
EOF

if [[ "${AUTO_UPDATE_SCHEDULE}" == "daily" || "${AUTO_UPDATE_SCHEDULE}" == "weekly" ]]; then
    cat > /etc/systemd/system/gworker-update.timer <<EOF
[Unit]
Description=Scheduled gWorker Unified Update (${AUTO_UPDATE_SCHEDULE})

[Timer]
OnCalendar=${AUTO_UPDATE_SCHEDULE}
RandomizedDelaySec=1h
Persistent=true

[Install]
WantedBy=timers.target
EOF
fi

if [[ "${INSTALL_GOOGLE_CHROME}" == "true" ]]; then
    section "Chroot: Installing Google Chrome (Direct from dl.google.com)"
    CHROME_ARGS=(--build-user "$USERNAME")
    if [[ -n "${CACHED_CHROME_DEB:-}" && -s "${CACHED_CHROME_DEB}" ]]; then
        CHROME_ARGS+=(--deb "${CACHED_CHROME_DEB}")
    fi
    /usr/local/bin/gworker-update-chrome "${CHROME_ARGS[@]}" \
        || warn "Google Chrome install failed; you can retry after boot with: sudo gworker-update-chrome"
fi

# --- 9. Stage Non-Sensitive Runtime Config & First-Boot Hooks -----------------
section "Chroot: Installing First-Boot Provisioners"

mkdir -p /usr/local/lib/gworker /var/lib/gworker/offline-apps
cp "${STAGE_DIR}/scripts/gworker-firstboot-root.sh" /usr/local/lib/gworker/firstboot-root.sh
cp "${STAGE_DIR}/scripts/gworker-firstboot-launcher.sh" /usr/local/lib/gworker/firstboot-launcher.sh
cp "${STAGE_DIR}/scripts/gworker-firstboot-user.sh" /usr/local/lib/gworker/firstboot-user.sh
cp "${STAGE_DIR}/scripts/gworker-autolock.sh" /usr/local/lib/gworker/autolock.sh
chmod 755 /usr/local/lib/gworker/*.sh

cp "${STAGE_DIR}/apps.txt" /var/lib/gworker/apps.txt

# Copy optional wallpaper & offline apps (no passwords ever stored here!)
WALLPAPER_DEST=""
shopt -s nullglob
for wp in "${STAGE_DIR}"/wallpaper.{jpg,jpeg,png,webp}; do
    [[ -f "$wp" ]] || continue
    WALLPAPER_DEST="/var/lib/gworker/$(basename "$wp")"
    cp "$wp" "$WALLPAPER_DEST"
    break
done
for f in "${STAGE_DIR}/offline-apps/"*; do
    [[ -e "$f" ]] || continue
    cp -a "$f" /var/lib/gworker/offline-apps/
done
# Stage USB-cached appima & upstream tarballs (owned by user so first-boot can delete after unpacking!)
if [[ -d "${STAGE_DIR}/cached-apps" ]]; then
    rm -rf /var/lib/gworker/cached-apps
    mkdir -p /var/lib/gworker/cached-apps
    cp -a "${STAGE_DIR}/cached-apps/." /var/lib/gworker/cached-apps/
    rm -f /var/lib/gworker/cached-apps/google-chrome.deb
    chown -R "${USERNAME}:${USERNAME}" /var/lib/gworker/cached-apps
fi
shopt -u nullglob

# Write clean non-sensitive runtime metadata for first-boot scripts
cat > /var/lib/gworker/runtime.env <<EOF
GWORKER_HOSTNAME="${HOSTNAME}"
GWORKER_USERNAME="${USERNAME}"
GWORKER_KEYMAP="${KEYMAP}"
GWORKER_KDE_THEME="${KDE_THEME}"
GWORKER_KDE_LAYOUT="${KDE_LAYOUT}"
GWORKER_WALLPAPER="${WALLPAPER_DEST}"
GWORKER_INSTALL_GOOGLE_CHROME="${INSTALL_GOOGLE_CHROME}"
GWORKER_INSTALL_GEMINI_APP="${INSTALL_GEMINI_APP}"
GWORKER_INSTALL_PORTAINER_APP="${INSTALL_PORTAINER_APP}"
GWORKER_ENABLE_HEADLESS_RDP="${ENABLE_HEADLESS_RDP}"
GWORKER_HEADLESS_AUTOLOCK="${HEADLESS_AUTOLOCK}"
GWORKER_DISABLE_AUTO_SUSPEND="${DISABLE_AUTO_SUSPEND}"
GWORKER_RDP_PORT="${RDP_PORT}"
GWORKER_INSTALL_DOCKER="${INSTALL_DOCKER}"
GWORKER_INSTALL_PORTAINER="${INSTALL_PORTAINER}"
GWORKER_INSTALL_LOCAL_LLM="${INSTALL_LOCAL_LLM}"
GWORKER_INSTALL_ANDROID_DEPS="${INSTALL_ANDROID_DEPS}"
GWORKER_ENABLE_XCHANGE_SHARE="${ENABLE_XCHANGE_SHARE}"
GWORKER_XCHANGE_SHARE_MODE="${XCHANGE_SHARE_MODE}"
GWORKER_INSTALL_APPIMA="${INSTALL_APPIMA}"
GWORKER_INSTALL_ANTIGRAVITY_CLI="${INSTALL_ANTIGRAVITY_CLI}"
GWORKER_INSTALL_BLENDER="${INSTALL_BLENDER}"
GWORKER_INSTALL_BLENDER_MCP="${INSTALL_BLENDER_MCP}"
GWORKER_APPIMA_REPO="${APPIMA_REPO}"
GWORKER_APPIMA_CHECK_INTERVAL="${APPIMA_CHECK_INTERVAL}"
GWORKER_JANITOR_WATCHER_INTERVAL="${JANITOR_WATCHER_INTERVAL}"
EOF
chmod 644 /var/lib/gworker/runtime.env /var/lib/gworker/apps.txt

# Stage optional one-shot Portainer admin credentials (root-only 0600, deleted
# immediately by gworker-firstboot-root.sh once Portainer initializes).
if [[ "${INSTALL_DOCKER}" == "true" && "${INSTALL_PORTAINER}" == "true" && -n "${PORTAINER_PASSWORD}" ]]; then
    P_USER="${PORTAINER_USER:-$USERNAME}"
    jq -n --arg u "$P_USER" --arg p "$PORTAINER_PASSWORD" '{Username: $u, Password: $p}' \
        > /var/lib/gworker/.portainer-init.json
    chmod 600 /var/lib/gworker/.portainer-init.json
    ok "Staged one-shot Portainer admin initialization for user '${P_USER}'."
fi

# System first-boot systemd oneshot (Portainer CE + initial Snapper baseline)
cat > /etc/systemd/system/gworker-firstboot-root.service <<'EOF'
[Unit]
Description=gWorker First-Boot System Provisioning (Portainer & Snapper Baseline)
Wants=network-online.target
After=network-online.target docker.service
ConditionPathExists=!/var/lib/gworker/.firstboot-root-done

[Service]
Type=oneshot
ExecStart=/usr/local/lib/gworker/firstboot-root.sh
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF

# User first-boot desktop autostart (opens visible Post-Install window on Boot #1)
mkdir -p /etc/xdg/autostart
cat > /etc/xdg/autostart/gworker-firstboot-user.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=gWorker First-Boot Setup
Comment=Applies KDE Breeze, layout, KRDP, and installs appima + ~/Apps
Exec=/usr/local/lib/gworker/firstboot-launcher.sh
OnlyShowIn=KDE;
X-KDE-Autostart-Phase=2
NoDisplay=true
EOF

# Headless Auto-Lock on graphical login (locks local console after SDDM auto-login)
if [[ "${ENABLE_HEADLESS_RDP}" == "true" && "${HEADLESS_AUTOLOCK}" == "true" ]]; then
    cat > /etc/xdg/autostart/gworker-autolock.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=gWorker Headless Session Auto-Lock
Comment=Locks local console immediately after SDDM auto-login
Exec=/usr/local/lib/gworker/autolock.sh
OnlyShowIn=KDE;
X-KDE-Autostart-Phase=2
NoDisplay=true
EOF
fi

# --- 9. Enable Systemd Services -----------------------------------------------
section "Chroot: Enabling System Services"

SERVICES=(
    NetworkManager.service
    bluetooth.service
    chronyd.service
    sddm.service
    sshd.service
    ufw.service
    fstrim.timer
    reflector.timer
    snapper-timeline.timer
    snapper-cleanup.timer
    grub-btrfsd.service
    gworker-firstboot-root.service
)

[[ "${INSTALL_DOCKER}" == "true" ]] && SERVICES+=(docker.service)
[[ "${INSTALL_ANDROID_DEPS}" == "true" ]] && SERVICES+=(libvirtd.service)
[[ "${INSTALL_LOCAL_LLM}" == "true" ]] && SERVICES+=(ollama.service)
if [[ "${AUTO_UPDATE_SCHEDULE}" == "daily" || "${AUTO_UPDATE_SCHEDULE}" == "weekly" ]]; then
    SERVICES+=(gworker-update.timer)
fi

for svc in "${SERVICES[@]}"; do
    if systemctl enable "$svc" >/dev/null 2>&1; then
        ok "Enabled ${svc}"
    else
        warn "Could not enable ${svc} (unit may not exist)."
    fi
done

ok "Phase 2 chroot setup complete."
