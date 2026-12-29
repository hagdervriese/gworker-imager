#!/usr/bin/env bash
# ==============================================================================
# gWorker — First-Boot User Provisioner (runs once in live Plasma 6 Wayland)
# ==============================================================================
set -Eeuo pipefail

STATE_DIR="${HOME}/.local/state/gworker"
DONE_MARKER="${STATE_DIR}/firstboot-user-done"
[[ -f "$DONE_MARKER" ]] && exit 0

mkdir -p "$STATE_DIR" "${HOME}/Apps"
LOG_FILE="${STATE_DIR}/firstboot-user.log"
exec > >(tee -a "$LOG_FILE") 2>&1

if [[ -t 1 ]]; then
    C_RESET=$'\033[0m'
    C_BOLD=$'\033[1m'
    C_BLUE=$'\033[38;5;39m'
    C_GREEN=$'\033[38;5;42m'
    C_YELLOW=$'\033[38;5;220m'
else
    C_RESET="" C_BOLD="" C_BLUE="" C_GREEN="" C_YELLOW=""
fi

clear || true
printf '%s==============================================================================%s\n' "${C_BLUE}${C_BOLD}" "${C_RESET}"
printf '%s  gWorker Post-Install is working!%s\n' "${C_YELLOW}${C_BOLD}" "${C_RESET}"
printf '%s  Please wait until all post-install jobs are finished.%s\n' "${C_BOLD}" "${C_RESET}"
printf '  Do not close this window — the workstation will reboot automatically when done.\n'
printf '%s==============================================================================%s\n\n' "${C_BLUE}${C_BOLD}" "${C_RESET}"

echo "[$(date -Is)] Starting gWorker user first-boot setup for ${USER}..."

# shellcheck source=/dev/null
source /var/lib/gworker/runtime.env

# Ensure Plasma desktop shell & D-Bus user session are fully initialized
sleep 4

# --- 1. Apply Stock KDE Breeze Theme & Optional Wallpaper ---------------------
if command -v plasma-apply-lookandfeel >/dev/null 2>&1; then
    case "${GWORKER_KDE_THEME:-breeze-dark}" in
        breeze-light)
            plasma-apply-lookandfeel -a org.kde.breeze.desktop || true
            ;;
        *)
            plasma-apply-lookandfeel -a org.kde.breezedark.desktop || true
            ;;
    esac
    echo "[$(date -Is)] Applied stock KDE theme: ${GWORKER_KDE_THEME:-breeze-dark}"
fi

# Snappy zero-delay animations (also improves Remmina RDP responsiveness) & default Chrome browser
if command -v kwriteconfig6 >/dev/null 2>&1; then
    kwriteconfig6 --file kdeglobals --group KDE --key AnimationDurationFactor 0 || true
    if [[ "${GWORKER_INSTALL_GOOGLE_CHROME:-true}" == "true" && -f /usr/share/applications/google-chrome.desktop ]]; then
        kwriteconfig6 --file kdeglobals --group General --key BrowserApplication "google-chrome.desktop" || true
    fi
    # Sync Plasma Wayland keyboard layout with KEYMAP from gworker.conf (e.g. de-latin1 -> de)
    if [[ -n "${GWORKER_KEYMAP:-}" ]]; then
        XKB_LAYOUT="${GWORKER_KEYMAP%%-*}"
        XKB_LAYOUT="${XKB_LAYOUT%%_*}"
        if [[ -n "$XKB_LAYOUT" ]]; then
            kwriteconfig6 --file kxkbrc --group Layout --key Use true || true
            kwriteconfig6 --file kxkbrc --group Layout --key LayoutList "$XKB_LAYOUT" || true
            echo "[$(date -Is)] Configured Plasma keyboard layout: ${XKB_LAYOUT}"
        fi
    fi
fi

if [[ -n "${GWORKER_WALLPAPER:-}" && -f "${GWORKER_WALLPAPER}" ]]; then
    mkdir -p "${HOME}/Pictures"
    WP_EXT="${GWORKER_WALLPAPER##*.}"
    USER_WP="${HOME}/Pictures/gworker-wallpaper.${WP_EXT}"
    cp "${GWORKER_WALLPAPER}" "${USER_WP}"
    if command -v plasma-apply-wallpaperimage >/dev/null 2>&1; then
        plasma-apply-wallpaperimage "${USER_WP}" || true
        echo "[$(date -Is)] Applied KDE desktop wallpaper: ${USER_WP}"
    fi
    if command -v kwriteconfig6 >/dev/null 2>&1; then
        kwriteconfig6 --file kscreenlockerrc \
            --group Greeter --group Wallpaper --group org.kde.image --group General \
            --key Image "file://${USER_WP}" || true
        echo "[$(date -Is)] Applied KDE lock screen wallpaper: ${USER_WP}"
    fi
fi

# Disable KDE PowerDevil idle auto-suspend on desktops (keeps normal laptop sleep)
IS_LAPTOP="false"
if compgen -G "/sys/class/power_supply/BAT*" >/dev/null 2>&1; then
    IS_LAPTOP="true"
fi
if [[ "${GWORKER_DISABLE_AUTO_SUSPEND:-auto}" == "true" || ( "${GWORKER_DISABLE_AUTO_SUSPEND:-auto}" == "auto" && "${IS_LAPTOP}" == "false" ) ]]; then
    if command -v kwriteconfig6 >/dev/null 2>&1; then
        kwriteconfig6 --file powerdevilrc --group AC --group SuspendAndShutdown --key AutoSuspendAction 0 || true
        echo "[$(date -Is)] Disabled KDE PowerDevil AC auto-suspend on desktop."
    fi
fi

# --- 2. Configure Native KDE Plasma 6 KRDP Server (Remmina-ready) -------------
if [[ "${GWORKER_ENABLE_HEADLESS_RDP:-true}" == "true" ]]; then
    echo "[$(date -Is)] Configuring KDE KRDP server on port ${GWORKER_RDP_PORT:-3389}..."
    KRDP_DIR="${HOME}/.local/share/krdpserver"
    mkdir -p "$KRDP_DIR"

    if [[ ! -f "${KRDP_DIR}/krdp.crt" || ! -f "${KRDP_DIR}/krdp.key" ]]; then
        openssl req -nodes -new -x509 \
            -keyout "${KRDP_DIR}/krdp.key" \
            -out "${KRDP_DIR}/krdp.crt" \
            -days 3650 \
            -batch \
            -subj "/CN=${GWORKER_HOSTNAME:-gworker}"
        chmod 600 "${KRDP_DIR}/krdp.key"
    fi

    if command -v kwriteconfig6 >/dev/null 2>&1; then
        kwriteconfig6 --file krdpserverrc --group General --key Certificate "${KRDP_DIR}/krdp.crt"
        kwriteconfig6 --file krdpserverrc --group General --key CertificateKey "${KRDP_DIR}/krdp.key"
        kwriteconfig6 --file krdpserverrc --group General --key SystemUserEnabled true
        kwriteconfig6 --file krdpserverrc --group General --key Autostart true
        kwriteconfig6 --file krdpserverrc --group General --key Port "${GWORKER_RDP_PORT:-3389}"
        kwriteconfig6 --file krdpserverrc --group General --key ListenPort "${GWORKER_RDP_PORT:-3389}"
    fi

    # Detect exact KRDP systemd user unit name across Plasma 6 releases
    KRDP_UNIT=""
    for candidate in app-org.kde.krdpserver.service plasma-krdp_server.service; do
        if systemctl --user list-unit-files "$candidate" 2>/dev/null | grep -q "$candidate"; then
            KRDP_UNIT="$candidate"
            break
        fi
    done

    if [[ -n "$KRDP_UNIT" ]]; then
        mkdir -p "${HOME}/.config/systemd/user/${KRDP_UNIT}.d"
        cat > "${HOME}/.config/systemd/user/${KRDP_UNIT}.d/override.conf" <<'EOF'
[Service]
NoNewPrivileges=false
EOF
        systemctl --user daemon-reload
        systemctl --user enable --now "$KRDP_UNIT" || true
        echo "[$(date -Is)] Enabled KRDP user service: ${KRDP_UNIT}"
    else
        echo "[$(date -Is)] WARNING: KRDP systemd user unit not found; enable Remote Desktop in System Settings."
    fi
fi

# --- 2b. Create Native KDE Desktop Web Apps (Gemini & Portainer via Chrome) ---
BROWSER_BIN=""
if [[ -x /usr/bin/google-chrome-stable ]]; then
    BROWSER_BIN="/usr/bin/google-chrome-stable"
elif command -v chromium >/dev/null 2>&1; then
    BROWSER_BIN="$(command -v chromium)"
fi

if [[ -n "$BROWSER_BIN" ]]; then
    ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
    APP_DIR="${HOME}/.local/share/applications"
    WEBAPP_DIR="${HOME}/.local/share/gworker-webapps"
    mkdir -p "$ICON_DIR" "$APP_DIR" "$WEBAPP_DIR"

    if [[ "${GWORKER_INSTALL_GEMINI_APP:-true}" == "true" ]]; then
        GEMINI_ICON="${ICON_DIR}/gworker-gemini.svg"
        cat > "${GEMINI_ICON}" <<'EOF'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <defs>
    <linearGradient id="g" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#4285F4"/>
      <stop offset="50%" stop-color="#9B72CB"/>
      <stop offset="100%" stop-color="#D96570"/>
    </linearGradient>
  </defs>
  <rect width="64" height="64" rx="14" fill="#131620"/>
  <path d="M32 10 C32 23 41 32 54 32 C41 32 32 41 32 54 C32 41 23 32 10 32 C23 32 32 23 32 10 Z" fill="url(#g)"/>
</svg>
EOF
        # Filename & StartupWMClass match Google Chrome's native Wayland app_id
        # so Plasma 6 binds the running window directly to its pinned dock icon.
        rm -f "${APP_DIR}/gworker-gemini.desktop"
        cat > "${APP_DIR}/chrome-gemini.google.com__-Default.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Gemini
GenericName=AI Assistant
Comment=Google Gemini Standalone Desktop App
Exec=${BROWSER_BIN} --ozone-platform-hint=auto --user-data-dir=${WEBAPP_DIR}/gemini --app=https://gemini.google.com
Icon=${GEMINI_ICON}
Terminal=false
Categories=Network;Utility;Development;
StartupWMClass=chrome-gemini.google.com__-Default
EOF
        echo "[$(date -Is)] Created KDE Desktop App: Gemini (${APP_DIR}/chrome-gemini.google.com__-Default.desktop)"
    fi

    if [[ "${GWORKER_INSTALL_DOCKER:-true}" == "true" && "${GWORKER_INSTALL_PORTAINER:-true}" == "true" && "${GWORKER_INSTALL_PORTAINER_APP:-true}" == "true" ]]; then
        PORTAINER_ICON="${ICON_DIR}/gworker-portainer.svg"
        cat > "${PORTAINER_ICON}" <<'EOF'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <rect width="64" height="64" rx="14" fill="#131620"/>
  <rect x="14" y="26" width="10" height="8" rx="1.5" fill="#13BEF9"/>
  <rect x="27" y="26" width="10" height="8" rx="1.5" fill="#13BEF9"/>
  <rect x="40" y="26" width="10" height="8" rx="1.5" fill="#13BEF9"/>
  <rect x="27" y="15" width="10" height="8" rx="1.5" fill="#3B82F6"/>
  <path d="M12 38 H52 C51 46 44 51 32 51 C20 51 13 46 12 38 Z" fill="#0EA5E9"/>
</svg>
EOF
        rm -f "${APP_DIR}/gworker-portainer.desktop"
        cat > "${APP_DIR}/chrome-localhost__-Default.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Portainer
GenericName=Docker Container Manager
Comment=Portainer CE Standalone Desktop App
Exec=${BROWSER_BIN} --ozone-platform-hint=auto --user-data-dir=${WEBAPP_DIR}/portainer --app=http://localhost:9000
Icon=${PORTAINER_ICON}
Terminal=false
Categories=System;Development;Network;
StartupWMClass=chrome-localhost__-Default
EOF
        echo "[$(date -Is)] Created KDE Desktop App: Portainer (${APP_DIR}/chrome-localhost__-Default.desktop)"
    fi

    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APP_DIR" || true
    command -v kbuildsycoca6 >/dev/null 2>&1 && kbuildsycoca6 --noincremental >/dev/null 2>&1 || true
fi

# --- 3. Helpers: Resolve Latest Official Antigravity & Android Studio URLs ----
resolve_antigravity_release() {
    local rel_json ver exec_id
    rel_json="$(curl -fsSL --connect-timeout 5 --max-time 15 \
        "https://antigravity-hub-auto-updater-974169037036.us-central1.run.app/releases" 2>/dev/null || true)"
    ver="$(printf '%s' "$rel_json" | jq -r '.[0].version // empty' 2>/dev/null || true)"
    exec_id="$(printf '%s' "$rel_json" | jq -r '.[0].execution_id // empty' 2>/dev/null || true)"
    if [[ -n "$ver" && -n "$exec_id" ]]; then
        printf 'https://storage.googleapis.com/antigravity-public/antigravity-hub/%s-%s/linux-x64/Antigravity.tar.gz\n' "$ver" "$exec_id"
    fi
}

resolve_android_studio_url() {
    curl -fsSL "https://developer.android.com/studio" \
        | grep -Eo 'https://[^"'\'' <>]+android-studio[^"'\'' <>]+linux\.tar\.gz' \
        | head -n1 || true
}

resolve_lm_studio_url() {
    curl -fsSI -L --connect-timeout 5 --max-time 15 -o /dev/null -w '%{url_effective}' \
        "https://lmstudio.ai/download/latest/linux/x64" 2>/dev/null || true
}

# --- 4. Integrate Latest appima into ~/Apps (USB Cache First, GitHub Fallback) -
APPIMA_BIN=""
if [[ "${GWORKER_INSTALL_APPIMA:-true}" == "true" ]]; then
    if command -v notify-send >/dev/null 2>&1; then
        notify-send "gWorker First-Boot" "Installing appima, Antigravity, Android Studio, and LM Studio into ~/Apps..." || true
    fi

    CACHED_APPIMA="$(find /var/lib/gworker/cached-apps/appima -maxdepth 1 -type f -iname 'appima*.AppImage' 2>/dev/null | head -n1 || true)"
    if [[ -n "$CACHED_APPIMA" && -s "$CACHED_APPIMA" ]]; then
        echo "[$(date -Is)] Using USB-cached appima: ${CACHED_APPIMA}"
        chmod +x "$CACHED_APPIMA"
        "$CACHED_APPIMA" config \
            --apps-dir "${HOME}/Apps" \
            --interval "${GWORKER_APPIMA_CHECK_INTERVAL:-daily}" || true
        "$CACHED_APPIMA" integrate-self || true
        APPIMA_BIN="$(find "${HOME}/Apps" -maxdepth 2 -type f -iname 'appima*.AppImage' | head -n1 || true)"
        echo "[$(date -Is)] appima integrated at: ${APPIMA_BIN:-not found}"
    else
        echo "[$(date -Is)] Waiting for network before fetching appima..."
        for _ in $(seq 1 30); do
            curl -fsSL --connect-timeout 3 https://api.github.com >/dev/null 2>&1 && break
            sleep 2
        done

        REPO_SLUG="${GWORKER_APPIMA_REPO#https://github.com/}"
        REPO_SLUG="${REPO_SLUG%.git}"
        REPO_SLUG="${REPO_SLUG%/}"

        TMP_APPIMA="$(mktemp -d /tmp/gworker-appima.XXXXXX)"
        RELEASE_JSON="$(curl -fsSL "https://api.github.com/repos/${REPO_SLUG}/releases/latest" || true)"

        if [[ -n "$RELEASE_JSON" ]]; then
            APPIMA_URL="$(printf '%s' "$RELEASE_JSON" | jq -r '.assets[] | select(.name | test("x86_64\\.AppImage$")) | .browser_download_url' | head -n1)"
            APPIMA_NAME="$(printf '%s' "$RELEASE_JSON" | jq -r '.assets[] | select(.name | test("x86_64\\.AppImage$")) | .name' | head -n1)"
            SUMS_URL="$(printf '%s' "$RELEASE_JSON" | jq -r '.assets[] | select(.name == "SHA256SUMS") | .browser_download_url' | head -n1)"

            if [[ -n "$APPIMA_URL" && "$APPIMA_URL" != "null" ]]; then
                echo "[$(date -Is)] Downloading ${APPIMA_NAME} from ${APPIMA_URL}..."
                curl -fL "$APPIMA_URL" -o "${TMP_APPIMA}/${APPIMA_NAME}"

                if [[ -n "$SUMS_URL" && "$SUMS_URL" != "null" ]]; then
                    curl -fL "$SUMS_URL" -o "${TMP_APPIMA}/SHA256SUMS"
                    (cd "$TMP_APPIMA" && grep " ${APPIMA_NAME}$" SHA256SUMS | sha256sum -c -)
                    echo "[$(date -Is)] SHA-256 checksum verified for ${APPIMA_NAME}."
                fi

                chmod +x "${TMP_APPIMA}/${APPIMA_NAME}"
                "${TMP_APPIMA}/${APPIMA_NAME}" config \
                    --apps-dir "${HOME}/Apps" \
                    --interval "${GWORKER_APPIMA_CHECK_INTERVAL:-daily}" || true
                "${TMP_APPIMA}/${APPIMA_NAME}" integrate-self || true

                APPIMA_BIN="$(find "${HOME}/Apps" -maxdepth 2 -type f -iname 'appima*.AppImage' | head -n1 || true)"
                echo "[$(date -Is)] appima integrated at: ${APPIMA_BIN:-not found}"
            fi
        else
            echo "[$(date -Is)] WARNING: Could not query GitHub releases for ${REPO_SLUG}."
        fi
        rm -rf "$TMP_APPIMA"
    fi
fi

# --- 5. Install Portable Apps from /var/lib/gworker/apps.txt & offline-apps ---
if [[ -n "$APPIMA_BIN" && -x "$APPIMA_BIN" ]]; then
    # Install any offline AppImages / tarballs dropped onto the USB stick
    shopt -s nullglob
    for local_pkg in /var/lib/gworker/offline-apps/*; do
        [[ -f "$local_pkg" ]] || continue
        echo "[$(date -Is)] Installing offline package via appima: $(basename "$local_pkg")"
        "$APPIMA_BIN" install "$local_pkg" --force || \
            echo "[$(date -Is)] WARNING: Failed to install offline package: $local_pkg"
    done
    shopt -u nullglob

    # Install declared upstream apps from apps.txt (preferring USB-cached local tarballs)
    STAGED_LIST="/var/lib/gworker/cached-apps/staged-apps.txt"
    if [[ -f /var/lib/gworker/apps.txt ]]; then
        while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
            line="${raw_line%%#*}"
            line="${line//$'\r'/}"
            line="$(printf '%s' "$line" | xargs)"
            [[ -z "$line" ]] && continue

            IFS='|' read -r src disp_name pattern <<< "$line"
            src="$(printf '%s' "${src:-}" | xargs)"
            disp_name="$(printf '%s' "${disp_name:-}" | xargs)"
            pattern="$(printf '%s' "${pattern:-}" | xargs)"
            checksum=""

            # Check if install.sh already staged a verified USB-cached archive for this key
            staged_match=""
            if [[ -f "$STAGED_LIST" ]]; then
                staged_match="$(awk -F'|' -v k="$src" '$1==k {print $2; exit}' "$STAGED_LIST" || true)"
            fi

            if [[ -n "$staged_match" && -s "$staged_match" ]]; then
                echo "[$(date -Is)] Using USB-cached archive for ${src}: ${staged_match}"
                src="$staged_match"
            elif [[ "$src" == "@antigravity" ]]; then
                echo "[$(date -Is)] Resolving latest official Antigravity tarball..."
                src="$(resolve_antigravity_release)"
                if [[ -z "$src" ]]; then
                    echo "[$(date -Is)] WARNING: Could not resolve Antigravity URL automatically."
                    continue
                fi
                [[ -z "$disp_name" ]] && disp_name="Antigravity"
            elif [[ "$src" == "@android-studio" ]]; then
                echo "[$(date -Is)] Resolving latest official Android Studio tarball..."
                src="$(resolve_android_studio_url)"
                if [[ -z "$src" ]]; then
                    echo "[$(date -Is)] WARNING: Could not resolve Android Studio URL automatically; install via appima GUI."
                    continue
                fi
                [[ -z "$disp_name" ]] && disp_name="Android Studio"
            elif [[ "$src" == "@lm-studio" ]]; then
                echo "[$(date -Is)] Resolving latest official LM Studio AppImage..."
                src="$(resolve_lm_studio_url)"
                if [[ -z "$src" || "$src" != *.AppImage ]]; then
                    echo "[$(date -Is)] WARNING: Could not resolve LM Studio URL automatically; install via appima GUI."
                    continue
                fi
                [[ -z "$disp_name" ]] && disp_name="LM Studio"
            fi

            cmd=("$APPIMA_BIN" install "$src" --force)
            [[ -n "$disp_name" ]] && cmd+=(--name "$disp_name")
            [[ -n "$pattern" ]] && cmd+=(--pattern "$pattern")
            [[ -n "$checksum" ]] && cmd+=(--checksum "$checksum")

            echo "[$(date -Is)] Running: ${cmd[*]}"
            "${cmd[@]}" || echo "[$(date -Is)] WARNING: appima install failed for ${src}"
        done < /var/lib/gworker/apps.txt
    fi

    # Free up temporary staging archives now that appima unpacked them into ~/Apps
    if [[ -d /var/lib/gworker/cached-apps ]]; then
        rm -rf /var/lib/gworker/cached-apps/* 2>/dev/null || true
    fi

    # Enable gWorker Janitor's background watcher & one-shot Boot #2 welcome launch if installed
    JANITOR_BIN="$(find "${HOME}/Apps" -maxdepth 2 -type f -iname '*janitor*.AppImage' 2>/dev/null | head -n1 || true)"
    if [[ -n "$JANITOR_BIN" && -x "$JANITOR_BIN" ]]; then
        if [[ "${GWORKER_JANITOR_WATCHER_INTERVAL:-weekly}" == "daily" || "${GWORKER_JANITOR_WATCHER_INTERVAL:-weekly}" == "weekly" ]]; then
            echo "[$(date -Is)] Enabling gWorker Janitor background watcher (${GWORKER_JANITOR_WATCHER_INTERVAL})..."
            "$JANITOR_BIN" service enable "${GWORKER_JANITOR_WATCHER_INTERVAL}" \
                || echo "[$(date -Is)] WARNING: Could not enable gworker-janitor watcher timer."
        fi

        # Schedule a one-shot launch of gWorker Janitor after the final reboot (Boot #2)
        # so new users immediately see their system health dashboard; self-deletes on run.
        mkdir -p "${HOME}/.config/autostart"
        cat > "${HOME}/.config/autostart/gworker-janitor-welcome.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=gWorker Janitor Welcome
Comment=One-shot launch of gWorker Janitor after initial install reboot
Exec=/bin/sh -c 'sleep 3; rm -f "\$HOME/.config/autostart/gworker-janitor-welcome.desktop"; exec "${JANITOR_BIN}"'
OnlyShowIn=KDE;
X-KDE-Autostart-Phase=2
NoDisplay=true
EOF
        echo "[$(date -Is)] Scheduled one-shot gWorker Janitor welcome launch for next boot."
    fi

    # Register Looky as default Image & PDF viewer if installed via appima
    LOOKY_DESKTOP="${HOME}/.local/share/applications/appima-looky.desktop"
    if [[ -f "$LOOKY_DESKTOP" ]] && command -v xdg-mime >/dev/null 2>&1; then
        LOOKY_MIMES="$(awk -F= '/^MimeType=/ {print $2; exit}' "$LOOKY_DESKTOP" | tr ';' ' ')"
        if [[ -n "$LOOKY_MIMES" ]]; then
            # shellcheck disable=SC2086
            xdg-mime default appima-looky.desktop $LOOKY_MIMES || true
            echo "[$(date -Is)] Set Looky (appima-looky.desktop) as default Image & PDF viewer."
        fi
    fi
fi

# --- 5b. Install Official Antigravity CLI (`agy`) to ~/.local/bin/agy ---------
if [[ "${GWORKER_INSTALL_ANTIGRAVITY_CLI:-true}" == "true" ]]; then
    echo "[$(date -Is)] Installing official Antigravity CLI (agy) to ${HOME}/.local/bin/agy..."
    if curl -fsSL https://antigravity.google/cli/install.sh | bash; then
        export PATH="${HOME}/.local/bin:${PATH}"
        echo "[$(date -Is)] Installed Antigravity CLI: $("${HOME}/.local/bin/agy" --version 2>/dev/null || echo 'ok')"
    else
        echo "[$(date -Is)] WARNING: Antigravity CLI install failed; retry later with: curl -fsSL https://antigravity.google/cli/install.sh | bash"
    fi
fi

# --- 5b2. Configure Blender (KRDP Mouse & Community MCP for Blender) ----------
if [[ "${GWORKER_INSTALL_BLENDER:-false}" == "true" ]] && command -v blender >/dev/null 2>&1; then
    echo "[$(date -Is)] Configuring Blender..."
    BLENDER_VER="$(blender --version 2>/dev/null | awk 'NR==1 {split($2,a,"."); print a[1]"."a[2]}')"
    BLENDER_MCP_INSTALLED="false"
    if [[ -n "$BLENDER_VER" ]]; then
        mkdir -p "${HOME}/.config/blender/${BLENDER_VER}/scripts/addons"
    fi

    if [[ "${GWORKER_INSTALL_BLENDER_MCP:-true}" == "true" ]] && command -v uvx >/dev/null 2>&1; then
        echo "[$(date -Is)] Installing community MCP for Blender addon via uvx..."
        if uvx mcp-for-blender install-addon; then
            BLENDER_MCP_INSTALLED="true"
            echo "[$(date -Is)] Installed MCP for Blender addon."
        else
            echo "[$(date -Is)] WARNING: uvx mcp-for-blender install-addon failed; retry later manually."
        fi

        # Register blender MCP server in Antigravity global mcp_config.json (preserving existing servers)
        python3 - "${HOME}/.gemini/config/mcp_config.json" <<'PY' || echo "[$(date -Is)] WARNING: Could not update ~/.gemini/config/mcp_config.json"
import json
import sys
from pathlib import Path

cfg_path = Path(sys.argv[1])
cfg_path.parent.mkdir(parents=True, exist_ok=True)
data = {}
if cfg_path.is_file():
    raw = cfg_path.read_text(encoding="utf-8").strip()
    if raw:
        data = json.loads(raw)
servers = data.setdefault("mcpServers", {})
servers.setdefault("blender", {"command": "uvx", "args": ["mcp-for-blender"]})
cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
PY
        echo "[$(date -Is)] Registered 'blender' MCP server in ${HOME}/.gemini/config/mcp_config.json"
    fi

    # Pre-configure Blender preferences: disable Continuous Grab for smooth KRDP
    # middle-mouse orbiting and auto-enable the installed blender_mcp addon.
    if [[ "${GWORKER_ENABLE_HEADLESS_RDP:-true}" == "true" || "$BLENDER_MCP_INSTALLED" == "true" ]]; then
        blender --background --python-expr "
import bpy
if '${GWORKER_ENABLE_HEADLESS_RDP:-true}' == 'true' and hasattr(bpy.context.preferences.inputs, 'use_mouse_continuous'):
    bpy.context.preferences.inputs.use_mouse_continuous = False
if '${BLENDER_MCP_INSTALLED}' == 'true':
    try:
        bpy.ops.preferences.addon_enable(module='blender_mcp')
    except Exception as exc:
        print('WARNING: Could not enable blender_mcp addon:', exc)
bpy.ops.wm.save_userpref()
" >/dev/null 2>&1 || echo "[$(date -Is)] WARNING: Could not pre-save Blender user preferences."
    fi
fi

# --- 5c. Apply gWorker 2-Panel Plasma 6 Layout & Pinned Dock Launchers --------
# Runs AFTER appima + Chrome web apps have written their .desktop files so every
# pinned launcher icon on the left dock resolves immediately!
if [[ "${GWORKER_KDE_LAYOUT:-gworker}" == "gworker" ]] && command -v qdbus6 >/dev/null 2>&1; then
    command -v kbuildsycoca6 >/dev/null 2>&1 && kbuildsycoca6 --noincremental >/dev/null 2>&1 || true
    sleep 2
    LAYOUT_JS="$(cat <<'EOJS'
var existing = panels();
for (var i = 0; i < existing.length; i++) {
    existing[i].remove();
}

// Top bar (32px, non-floating, opaque)
var topBar = new Panel;
topBar.location = "top";
topBar.height = 32;
topBar.floating = false;
topBar.opacity = "opaque";

topBar.addWidget("org.kde.plasma.panelspacer");

var clock = topBar.addWidget("org.kde.plasma.digitalclock");
clock.currentConfigGroup = ["Appearance"];
clock.writeConfig("dateFormat", "custom");
clock.writeConfig("customDateFormat", "d. MMM");
clock.writeConfig("dateDisplayFormat", "BesideTime");

topBar.addWidget("org.kde.plasma.panelspacer");
topBar.addWidget("org.kde.plasma.marginsseparator");
topBar.addWidget("org.kde.plasma.systemtray");

var power = topBar.addWidget("org.kde.plasma.lock_logout");
power.currentConfigGroup = ["General"];
power.writeConfig("show_lockScreen", false);
power.writeConfig("show_requestLogoutScreen", false);
power.writeConfig("show_requestShutDown", true);

// Left dock (46px, non-floating, opaque)
var dock = new Panel;
dock.location = "left";
dock.height = 46;
dock.floating = false;
dock.opacity = "opaque";

var kickoff = dock.addWidget("org.kde.plasma.kickoff");
kickoff.currentConfigGroup = ["General"];
kickoff.writeConfig("primaryActions", 1);
kickoff.writeConfig("systemFavorites", ["lock-screen", "logout", "save-session", "switch-user"]);

dock.addWidget("org.kde.plasma.pager");

var tasks = dock.addWidget("org.kde.plasma.icontasks");
tasks.currentConfigGroup = ["General"];
tasks.writeConfig("launchers", [
    "preferred://browser",
    "preferred://filemanager",
    "applications:appima-antigravity.desktop",
    "applications:chrome-gemini.google.com__-Default.desktop",
    "applications:appima-lm-studio.desktop",
    "applications:ai.opencode.desktop.desktop",
    "applications:org.kde.konsole.desktop"
]);

dock.addWidget("org.kde.plasma.marginsseparator");
dock.addWidget("org.kde.plasma.devicenotifier");
dock.addWidget("org.kde.plasma.panelspacer");
dock.addWidget("org.kde.plasma.trash");
dock.addWidget("org.kde.plasma.showdesktop");
EOJS
)"
    if qdbus6 org.kde.plasmashell /PlasmaShell org.kde.PlasmaShell.evaluateScript "$LAYOUT_JS"; then
        echo "[$(date -Is)] Applied gWorker Plasma 6 layout (top bar + left dock + pinned launchers)."
    else
        echo "[$(date -Is)] WARNING: Failed to apply gWorker Plasma 6 layout via qdbus6."
    fi
fi

# --- 6. Wait for System Post-Install Service (Portainer CE & Snapper) ---------
echo ""
echo "[$(date -Is)] Checking system post-install service (Portainer CE & Snapper baseline)..."
if [[ ! -f /var/lib/gworker/.firstboot-root-done ]]; then
    echo "Waiting for gworker-firstboot-root.service to finish..."
    for _ in $(seq 1 90); do
        [[ -f /var/lib/gworker/.firstboot-root-done ]] && break
        sleep 2
    done
fi
if [[ -f /var/lib/gworker/.firstboot-root-done ]]; then
    echo "[$(date -Is)] System post-install service completed."
else
    echo "[$(date -Is)] WARNING: System post-install still running in background (see /var/log/gworker-firstboot-root.log)."
fi

touch "$DONE_MARKER"
echo "[$(date -Is)] All gWorker post-install jobs complete."

if command -v notify-send >/dev/null 2>&1; then
    notify-send "gWorker Post-Install Complete" "All post-install jobs are done. Rebooting in 10 seconds..." || true
fi

printf '\n%s==============================================================================%s\n' "${C_GREEN}${C_BOLD}" "${C_RESET}"
printf '%s  All gWorker Post-Install jobs are complete!%s\n' "${C_GREEN}${C_BOLD}" "${C_RESET}"
printf '  Your workstation will reboot automatically in 10 seconds to finalize setup.\n'
printf '  (Press Ctrl+C to cancel automatic reboot and stay on the desktop.)\n'
printf '%s==============================================================================%s\n\n' "${C_GREEN}${C_BOLD}" "${C_RESET}"

for sec in $(seq 10 -1 1); do
    printf '\r  Rebooting in %2d second(s)... ' "$sec"
    sleep 1
done
printf '\n\nTriggering graceful KDE Plasma reboot...\n'

sync
qdbus6 org.kde.Shutdown /Shutdown logoutAndReboot 2>/dev/null || systemctl reboot
