#!/usr/bin/env bash
# ==============================================================================
# gWorker — Headless Auto-Lock Hook
# ==============================================================================
# Locks the local graphical console right after SDDM auto-login so physical
# access remains password-protected while KRDP stays ready in the background.
# ==============================================================================
set -euo pipefail

# Do not lock the screen on Boot #1 while the visible Post-Install window runs
# (Boot #1 automatically reboots when post-install finishes; Boot #2+ locks normally).
[[ -f "${HOME}/.local/state/gworker/firstboot-user-done" ]] || exit 0

# Give Plasma & KRDP a few seconds to finish initializing on login
sleep 4
loginctl lock-session "${XDG_SESSION_ID:-}" 2>/dev/null || loginctl lock-sessions 2>/dev/null || true
