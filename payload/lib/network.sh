#!/usr/bin/env bash
# ==============================================================================
# gWorker Installer — Live Environment Network & Mirror Setup
# ==============================================================================

[[ -n "${_GWORKER_NETWORK_LOADED:-}" ]] && return 0
_GWORKER_NETWORK_LOADED=1

has_internet() {
    curl -fsSL --connect-timeout 5 --max-time 10 https://archlinux.org/ >/dev/null 2>&1
}

ensure_network() {
    section "Network & Clock Pre-Flight"

    if has_internet; then
        ok "Internet connection already active."
    else
        info "Waiting briefly for Ethernet DHCP..."
        local i
        for i in $(seq 1 10); do
            if has_internet; then
                ok "Ethernet connection established."
                break
            fi
            sleep 1
        done
    fi

    if ! has_internet && [[ -n "${WIFI_SSID:-}" ]]; then
        info "Attempting Wi-Fi connection to '${WIFI_SSID}' via iwd..."
        systemctl start iwd.service >/dev/null 2>&1 || true
        sleep 2

        local wifi_dev
        wifi_dev="$(iwctl device list 2>/dev/null | awk '/station/ {print $2; exit}')"
        [[ -n "$wifi_dev" ]] || die "No Wi-Fi adapter detected for WIFI_SSID='${WIFI_SSID}'."

        iwctl station "$wifi_dev" scan >/dev/null 2>&1 || true
        sleep 3
        if [[ -n "${WIFI_PASSWORD:-}" ]]; then
            iwctl --passphrase "$WIFI_PASSWORD" station "$wifi_dev" connect "$WIFI_SSID" \
                || die "Failed to connect to Wi-Fi network '${WIFI_SSID}'."
        else
            iwctl station "$wifi_dev" connect "$WIFI_SSID" \
                || die "Failed to connect to open Wi-Fi network '${WIFI_SSID}'."
        fi

        info "Waiting for Wi-Fi DHCP & internet..."
        for i in $(seq 1 20); do
            if has_internet; then
                ok "Wi-Fi connected and online."
                break
            fi
            sleep 1
        done
    fi

    has_internet || die "No internet access! Connect Ethernet or set WIFI_SSID/WIFI_PASSWORD in gworker.conf."

    info "Synchronizing system clock via NTP..."
    timedatectl set-ntp true >/dev/null 2>&1 || true
    sleep 2
    ok "System time: $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
}

configure_mirrors() {
    section "Configuring Official Arch Mirrors"

    if command -v reflector >/dev/null 2>&1; then
        local -a cmd=(
            reflector
            --protocol https
            --age 12
            --latest 15
            --sort rate
            --save /etc/pacman.d/mirrorlist
        )
        if [[ -n "${MIRROR_COUNTRIES:-}" ]]; then
            cmd+=(--country "$MIRROR_COUNTRIES")
        fi

        info "Selecting fastest HTTPS mirrors via reflector..."
        if "${cmd[@]}"; then
            ok "Mirrorlist updated via reflector."
            return 0
        else
            warn "reflector failed or timed out; keeping existing Arch mirrorlist."
        fi
    else
        warn "reflector not available in live image; using default mirrorlist."
    fi
}
