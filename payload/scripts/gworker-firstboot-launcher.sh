#!/usr/bin/env bash
# ==============================================================================
# gWorker — First-Boot Post-Install Window Launcher
# ==============================================================================
# Exits silently in 1ms on Boot #2+. On Boot #1, opens a visible Konsole window
# showing live Post-Install progress until all jobs finish and trigger reboot.
# ==============================================================================
set -euo pipefail

DONE_MARKER="${HOME}/.local/state/gworker/firstboot-user-done"
[[ -f "$DONE_MARKER" ]] && exit 0

# Give Plasma shell a moment to appear so the window opens cleanly on top
sleep 2

if command -v konsole >/dev/null 2>&1; then
    exec konsole --title "gWorker Post-Install — Please Wait" -e /usr/local/lib/gworker/firstboot-user.sh
else
    exec /usr/local/lib/gworker/firstboot-user.sh
fi
