#!/usr/bin/env bash
# ==============================================================================
# gWorker — Unified System & Workstation Updater
# ==============================================================================
# Updates every layer of gWorker in one safe, logged run:
#   1. Arch Linux OS packages (pacman -Syu, protected by snap-pac Btrfs snapshots)
#   2. Pacman cache cleanup (paccache -rk2)
#   3. Google Chrome (direct from dl.google.com, only if a newer version exists)
#   4. Portainer CE container (only recreated if a newer :lts digest is pulled)
#   5. appima & managed portable apps in ~/Apps (incl. OpenCode & GitHub AppImages)
#
# Usage:
#   sudo gworker-update                # Interactive full update
#   sudo gworker-update --unattended   # Non-interactive (used by systemd timer)
# ==============================================================================
set -Eeuo pipefail

(( EUID == 0 )) || { echo "[ERR] Run as root (e.g. sudo gworker-update)." >&2; exit 1; }

UNATTENDED="false"
for arg in "$@"; do
    case "$arg" in
        --unattended) UNATTENDED="true" ;;
        -h|--help)
            echo "Usage: sudo gworker-update [--unattended]"
            exit 0
            ;;
    esac
done

LOG_FILE="/var/log/gworker-update.log"
if [[ "$UNATTENDED" == "true" ]]; then
    exec >>"$LOG_FILE" 2>&1
else
    exec > >(tee -a "$LOG_FILE") 2>&1
fi

echo ""
echo "=============================================================================="
echo "  gWorker Unified Update — $(date '+%Y-%m-%d %H:%M:%S') (unattended=${UNATTENDED})"
echo "=============================================================================="

# Load workstation metadata if available
GWORKER_USERNAME="${SUDO_USER:-}"
if [[ -f /var/lib/gworker/runtime.env ]]; then
    # shellcheck source=/dev/null
    source /var/lib/gworker/runtime.env
fi
if [[ -z "${GWORKER_USERNAME:-}" || "${GWORKER_USERNAME}" == "root" ]]; then
    GWORKER_USERNAME="$(awk -F: '$3 >= 1000 && $3 < 65534 {print $1; exit}' /etc/passwd)"
fi

# Guard against overlapping runs
LOCK_FILE="/run/gworker-update.lock"
exec 9>"$LOCK_FILE"
flock -n 9 || { echo "[WARN] Another gworker-update instance is already running. Exiting."; exit 0; }

# Verify network reachability before starting
if ! curl -fsSL --connect-timeout 5 --max-time 10 https://archlinux.org/ >/dev/null 2>&1; then
    echo "[WARN] No internet connection; skipping update."
    exit 0
fi

# --- 1. Official Arch Linux Packages (protected by snap-pac + grub-btrfs) -----
echo "[1/5] Updating Arch Linux packages (pacman -Syu)..."
if [[ -f /var/lib/pacman/db.lck ]]; then
    echo "[WARN] /var/lib/pacman/db.lck exists; skipping pacman step to avoid conflict."
else
    if [[ "$UNATTENDED" == "true" ]]; then
        pacman -Syu --noconfirm || echo "[WARN] pacman -Syu exited with warnings/errors; inspect ${LOG_FILE}."
    else
        pacman -Syu
    fi
fi

# --- 2. Pacman Cache Housekeeping (keep last 2 versions) ----------------------
echo "[2/5] Pruning old pacman package cache..."
if command -v paccache >/dev/null 2>&1; then
    paccache -rk2 || true
    paccache -ruk0 || true
else
    echo "[INFO] paccache not installed; skipping cache cleanup."
fi

# --- 3. Google Chrome (direct from dl.google.com, version-checked) ------------
echo "[3/5] Checking Google Chrome for updates..."
if command -v gworker-update-chrome >/dev/null 2>&1 && pacman -Q google-chrome >/dev/null 2>&1; then
    gworker-update-chrome --build-user "$GWORKER_USERNAME" --if-needed \
        || echo "[WARN] Google Chrome update check failed."
else
    echo "[INFO] Google Chrome not installed; skipping."
fi

# --- 4. Portainer CE Container (if installed & running) -----------------------
echo "[4/5] Checking Portainer CE container..."
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1 && docker container inspect portainer >/dev/null 2>&1; then
    OLD_IMG="$(docker inspect --format='{{.Image}}' portainer 2>/dev/null || true)"
    docker pull -q portainer/portainer-ce:lts >/dev/null || true
    NEW_IMG="$(docker image inspect --format='{{.Id}}' portainer/portainer-ce:lts 2>/dev/null || true)"

    if [[ -n "$NEW_IMG" && "$OLD_IMG" != "$NEW_IMG" ]]; then
        echo "[INFO] Newer Portainer CE image pulled; recreating container (data preserved)..."
        docker stop portainer >/dev/null || true
        docker rm portainer >/dev/null || true
        docker run -d \
            -p 127.0.0.1:9000:9000 \
            -p 9443:9443 \
            --name portainer \
            --restart=always \
            -v /var/run/docker.sock:/var/run/docker.sock \
            -v portainer_data:/data \
            portainer/portainer-ce:lts \
            --no-setup-token >/dev/null
        echo "[ OK ] Portainer CE updated."
    else
        echo "[ OK ] Portainer CE is already up to date."
    fi
else
    echo "[INFO] Docker/Portainer not active; skipping."
fi

# --- 5. appima & Portable Apps in ~/Apps --------------------------------------
echo "[5/5] Updating appima & managed apps in ~/Apps..."
if [[ -n "${GWORKER_USERNAME:-}" ]]; then
    USER_HOME="$(getent passwd "$GWORKER_USERNAME" | cut -d: -f6)"
    APPIMA_BIN="$(find "${USER_HOME}/Apps" -maxdepth 2 -type f -iname 'appima*.AppImage' 2>/dev/null | head -n1 || true)"
    if [[ -n "$APPIMA_BIN" && -x "$APPIMA_BIN" ]]; then
        su - "$GWORKER_USERNAME" -c "'${APPIMA_BIN}' update --all" \
            || echo "[WARN] appima update reported warnings."
    else
        echo "[INFO] appima not found in ${USER_HOME}/Apps; skipping."
    fi
fi

# --- Check if a newer kernel was installed (never force-reboots automatically) -
RUNNING_KVER="$(uname -r)"
if [[ ! -d "/usr/lib/modules/${RUNNING_KVER}" ]]; then
    echo ""
    echo "[INFO] A new Linux kernel was installed (running: ${RUNNING_KVER})."
    echo "       Reboot when convenient to activate the new kernel."
fi

echo "[ OK ] gWorker unified update finished at $(date '+%Y-%m-%d %H:%M:%S')."
