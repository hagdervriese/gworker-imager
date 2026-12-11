#!/usr/bin/env bash
# ==============================================================================
# gWorker Live Boot Bootstrapper (baked into read-only Partition 1)
# ==============================================================================
# Waits for the writable GWORKER USB partition, mounts it RW at /run/gworker,
# and launches /run/gworker/install.sh. Drops to an interactive root shell if
# the installer exits or if the GWORKER partition cannot be found.
# ==============================================================================
set -uo pipefail

# Guard against double-launch if both script= and custom systemd unit exist
LOCK_FILE="/run/gworker-bootstrap.lock"
if [[ -f "$LOCK_FILE" ]]; then
    exit 0
fi
touch "$LOCK_FILE"

MOUNT_POINT="/run/gworker"
mkdir -p "$MOUNT_POINT"

clear || true
printf '\033[1;34m==============================================================================\033[0m\n'
printf '\033[1m  gWorker Live Bootstrapper — Locating GWORKER Configuration Partition...\033[0m\n'
printf '\033[1;34m==============================================================================\033[0m\n\n'

# Wait briefly for udev/storage devices on fast official ArchISO boots
udevadm settle --timeout=15 >/dev/null 2>&1 || true

DEV=""
for _ in $(seq 1 20); do
    udevadm settle >/dev/null 2>&1 || true
    DEV="$(blkid -L GWORKER 2>/dev/null || true)"
    [[ -b "$DEV" ]] && break
    sleep 1
done

if [[ -z "$DEV" || ! -b "$DEV" ]]; then
    printf '\033[1;31m[ERR]\033[0m Could not find partition labeled GWORKER.\n'
    printf '      Ensure Partition 2 of the USB drive is labeled GWORKER.\n'
    printf '      Dropping to emergency root shell...\n\n'
    exec /bin/bash -l
fi

if ! mountpoint -q "$MOUNT_POINT"; then
    if ! mount -o rw,umask=000 "$DEV" "$MOUNT_POINT"; then
        printf '\033[1;31m[ERR]\033[0m Failed to mount %s at %s.\n' "$DEV" "$MOUNT_POINT"
        exec /bin/bash -l
    fi
fi

# Apply configured console keyboard layout from gworker.conf right away
# (so prompts and any recovery shell already use your familiar keyboard layout)
if [[ -f "${MOUNT_POINT}/gworker.conf" ]] && command -v loadkeys >/dev/null 2>&1; then
    LIVE_KEYMAP="$(tr -d '\r' < "${MOUNT_POINT}/gworker.conf" | awk -F= '/^[[:space:]]*KEYMAP=/ {gsub(/^["'\'' ]+|["'\'' ]+$/, "", $2); sub(/[[:space:]]*#.*/, "", $2); gsub(/["'\'']/, "", $2); print $2; exit}')"
    if [[ -n "$LIVE_KEYMAP" ]]; then
        loadkeys "$LIVE_KEYMAP" >/dev/null 2>&1 && \
            printf '\033[1;32m[ OK ]\033[0m Loaded live keyboard layout: %s\n' "$LIVE_KEYMAP"
    fi
fi

INSTALLER="${MOUNT_POINT}/install.sh"
if [[ ! -f "$INSTALLER" ]]; then
    printf '\033[1;31m[ERR]\033[0m %s not found on %s.\n' "$INSTALLER" "$DEV"
    printf '      Dropping to root shell...\n\n'
    exec /bin/bash -l
fi

# Run via bash directly (FAT32 mount may not preserve +x bit uniformly)
bash "$INSTALLER"
EXIT_CODE=$?

if (( EXIT_CODE != 0 )); then
    printf '\n\033[1;31m[ERR]\033[0m Installer exited with status %d.\n' "$EXIT_CODE"
    printf '      Inspect logs under %s/logs/ or re-run: bash %s\n\n' "$MOUNT_POINT" "$INSTALLER"
else
    printf '\nInstaller returned to shell. Re-run anytime with: bash %s\n\n' "$INSTALLER"
fi

exec /bin/bash -l
