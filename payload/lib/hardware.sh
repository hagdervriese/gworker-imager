#!/usr/bin/env bash
# ==============================================================================
# gWorker Installer — Universal Hardware & Dynamic Stack Detection
# ==============================================================================

[[ -n "${_GWORKER_HARDWARE_LOADED:-}" ]] && return 0
_GWORKER_HARDWARE_LOADED=1

DETECTED_CPU_VENDOR="unknown"
DETECTED_CPU_UCODE=""
DETECTED_GPU_VENDOR="none"
DETECTED_GPU_DESC="Generic / Virtual GPU"
DETECTED_HAS_AMD_IGPU="false"
DETECTED_HAS_INTEL_IGPU="false"
DETECTED_DRM_CONNECTOR=""

detect_hardware() {
    section "Detecting Hardware (Universal Profile)"

    # --- CPU Microcode --------------------------------------------------------
    local vendor_id
    vendor_id="$(awk -F: '/vendor_id/ {gsub(/^[ \t]+/, "", $2); print $2; exit}' /proc/cpuinfo)"
    case "$vendor_id" in
        AuthenticAMD)
            DETECTED_CPU_VENDOR="amd"
            DETECTED_CPU_UCODE="amd-ucode"
            ;;
        GenuineIntel)
            DETECTED_CPU_VENDOR="intel"
            DETECTED_CPU_UCODE="intel-ucode"
            ;;
        *)
            DETECTED_CPU_VENDOR="other"
            DETECTED_CPU_UCODE=""
            ;;
    esac
    info "CPU vendor: ${DETECTED_CPU_VENDOR} (microcode: ${DETECTED_CPU_UCODE:-none})"

    # --- GPU Vendor -----------------------------------------------------------
    local lspci_gpu=""
    if command -v lspci >/dev/null 2>&1; then
        lspci_gpu="$(lspci -nn | grep -iE 'VGA compatible controller|3D controller|Display controller' || true)"
    fi

    # Also note presence of secondary integrated GPUs (e.g. Ryzen G APU + discrete NVIDIA)
    if printf '%s\n' "$lspci_gpu" | grep -qiE 'AMD/ATI|Advanced Micro Devices|Radeon'; then
        DETECTED_HAS_AMD_IGPU="true"
    fi
    if printf '%s\n' "$lspci_gpu" | grep -qi 'Intel'; then
        DETECTED_HAS_INTEL_IGPU="true"
    fi

    if [[ "${GPU_VENDOR:-auto}" != "auto" ]]; then
        DETECTED_GPU_VENDOR="${GPU_VENDOR,,}"
        DETECTED_GPU_DESC="Configured override (${DETECTED_GPU_VENDOR})"
    else
        # Prefer discrete NVIDIA or AMD GPUs over integrated Intel / virtual adapters
        if printf '%s\n' "$lspci_gpu" | grep -qi 'NVIDIA'; then
            DETECTED_GPU_VENDOR="nvidia"
            DETECTED_GPU_DESC="$(printf '%s\n' "$lspci_gpu" | grep -i 'NVIDIA' | head -n1)"
        elif printf '%s\n' "$lspci_gpu" | grep -qiE 'AMD/ATI|Advanced Micro Devices|Radeon'; then
            DETECTED_GPU_VENDOR="amd"
            DETECTED_GPU_DESC="$(printf '%s\n' "$lspci_gpu" | grep -iE 'AMD/ATI|Advanced Micro Devices|Radeon' | head -n1)"
        elif printf '%s\n' "$lspci_gpu" | grep -qi 'Intel'; then
            DETECTED_GPU_VENDOR="intel"
            DETECTED_GPU_DESC="$(printf '%s\n' "$lspci_gpu" | grep -i 'Intel' | head -n1)"
        else
            DETECTED_GPU_VENDOR="none"
            DETECTED_GPU_DESC="${lspci_gpu:-Virtual/Generic GPU}"
        fi
    fi
    info "GPU profile: ${DETECTED_GPU_VENDOR} — ${DETECTED_GPU_DESC}"

    # --- Primary DRM connector (ONLY for headless desktops without built-in laptop panel) ---
    local has_internal_panel="false"
    local conn_path conn_name
    for conn_path in /sys/class/drm/card*-*; do
        [[ -d "$conn_path" ]] || continue
        conn_name="${conn_path##*/}"
        conn_name="${conn_name#card*-}"
        if [[ "$conn_name" =~ ^(eDP|LVDS|DSI) ]]; then
            has_internal_panel="true"
            break
        fi
    done

    if [[ "$has_internal_panel" == "true" ]]; then
        DETECTED_DRM_CONNECTOR=""
        info "Internal laptop display panel detected (skipping forced external DRM connector)."
    else
        # Only pick a physically CONNECTED connector (forcing 'D' on an unplugged
        # DisplayPort like DP-1 causes amdgpu black screens on boot!).
        local conn_status
        for conn_path in /sys/class/drm/card*-*; do
            [[ -d "$conn_path" ]] || continue
            conn_status="$(cat "${conn_path}/status" 2>/dev/null || echo unknown)"
            [[ "$conn_status" == "connected" ]] || continue
            conn_name="${conn_path##*/}"
            conn_name="${conn_name#card*-}"
            # Prefer HDMI over DisplayPort
            if [[ "$conn_name" =~ ^HDMI ]]; then
                DETECTED_DRM_CONNECTOR="$conn_name"
                break
            fi
            [[ -z "$DETECTED_DRM_CONNECTOR" ]] && DETECTED_DRM_CONNECTOR="$conn_name"
        done
        if [[ -n "$DETECTED_DRM_CONNECTOR" ]]; then
            info "Connected desktop DRM connector: ${DETECTED_DRM_CONNECTOR}"
        fi
    fi
}

# Appends hardware- and feature-specific official Arch packages to array $1
append_dynamic_packages() {
    local -n _pkg_arr="$1"

    # CPU microcode
    [[ -n "$DETECTED_CPU_UCODE" ]] && _pkg_arr+=("$DETECTED_CPU_UCODE")

    # GPU graphics + compute drivers
    case "$DETECTED_GPU_VENDOR" in
        amd)
            _pkg_arr+=(mesa vulkan-radeon libva-mesa-driver)
            if [[ "${INSTALL_LOCAL_LLM}" == "true" ]]; then
                _pkg_arr+=(ollama-vulkan)
            fi
            ;;
        nvidia)
            _pkg_arr+=(nvidia-open-dkms nvidia-utils libva-nvidia-driver egl-wayland)
            # Support hybrid setups like Ryzen G (Vega iGPU) + discrete NVIDIA card
            [[ "$DETECTED_HAS_AMD_IGPU" == "true" ]] && _pkg_arr+=(mesa vulkan-radeon libva-mesa-driver)
            [[ "$DETECTED_HAS_INTEL_IGPU" == "true" ]] && _pkg_arr+=(mesa vulkan-intel intel-media-driver)
            if [[ "${INSTALL_LOCAL_LLM}" == "true" ]]; then
                _pkg_arr+=(ollama-cuda)
            fi
            ;;
        intel)
            _pkg_arr+=(mesa vulkan-intel intel-media-driver)
            if [[ "${INSTALL_LOCAL_LLM}" == "true" ]]; then
                _pkg_arr+=(ollama-vulkan)
            fi
            ;;
        *)
            _pkg_arr+=(mesa)
            if [[ "${INSTALL_LOCAL_LLM}" == "true" ]]; then
                _pkg_arr+=(ollama)
            fi
            ;;
    esac

    # Docker runtime
    if [[ "${INSTALL_DOCKER}" == "true" ]]; then
        _pkg_arr+=(docker docker-compose docker-buildx)
    fi

    # Android Studio & Emulator host dependencies (KVM/QEMU + udev + JDK + adb)
    if [[ "${INSTALL_ANDROID_DEPS}" == "true" ]]; then
        _pkg_arr+=(jdk21-openjdk android-tools android-udev qemu-desktop libvirt dnsmasq edk2-ovmf)
    fi

    # Optional Blender 3D creation suite (with Wayland libdecor support)
    if [[ "${INSTALL_BLENDER}" == "true" ]]; then
        _pkg_arr+=(blender libdecor)
    fi

    # Authenticated ~/xchange LAN file share (SMB3 + mDNS + Windows discovery)
    if [[ "${ENABLE_XCHANGE_SHARE}" == "true" ]]; then
        _pkg_arr+=(samba avahi nss-mdns wsdd)
    fi

    # Language packs & spellcheck dictionaries matching LOCALE / EXTRA_LOCALES
    local all_locales="${LOCALE:-} ${EXTRA_LOCALES:-}"
    if [[ "$all_locales" == *de_* ]]; then
        _pkg_arr+=(firefox-i18n-de hunspell-de)
    fi
    if [[ "$all_locales" == *en_* ]]; then
        _pkg_arr+=(hunspell-en_us)
    fi
}
