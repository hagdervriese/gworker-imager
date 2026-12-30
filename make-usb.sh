#!/usr/bin/env bash
# ==============================================================================
# gWorker — 3-Partition Bootable UEFI USB & Disk Image Creator
# ==============================================================================
# Creates a standard UEFI GPT disk using the OFFICIAL Arch Linux ISO (no Docker
# or mkarchiso required!) with ArchISO's native `script=` auto-boot hook:
#   Partition 1 (GWORK_BOOT,  2.0 GiB FAT32 ESP): Official Arch live ISO + bootstrap
#   Partition 2 (GWORKER,     256 MiB FAT32)    : Writable config & installer payload
#   Partition 3 (GWORK_CACHE, remainder ext4)   : Persistent smart installrepo/ cache
#                                                 (auto-created on media >= 4 GiB)
#
# Cache preservation guarantee:
#   Re-running --device or --image against an existing 3-partition gWorker stick
#   refreshes ONLY Partition 1 & Partition 2 and PRESERVES GWORK_CACHE untouched,
#   unless --clear-cache is passed explicitly.
#
# Usage:
#   ./make-usb.sh --fetch-iso
#   sudo ./make-usb.sh --image out/gworker-usb.img [--size-mb 10240] [--clear-cache]
#   sudo ./make-usb.sh --device /dev/sdX [--clear-cache] [--overwrite-config] [--yes]
#   sudo ./make-usb.sh --update-payload /dev/sdX [--overwrite-config]
#   sudo ./make-usb.sh --clear-cache /dev/sdX [--yes]
# ==============================================================================
set -Eeuo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
OUT_DIR="${REPO_DIR}/out"
OFFICIAL_ISO_URL="https://geo.mirror.pkgbuild.com/iso/latest/archlinux-x86_64.iso"
OFFICIAL_SUMS_URL="https://geo.mirror.pkgbuild.com/iso/latest/sha256sums.txt"
OFFICIAL_ISO_PATH="${OUT_DIR}/archlinux-x86_64.iso"
BOOTSTRAP_SCRIPT="${REPO_DIR}/boot/gworker-bootstrap.sh"
PAYLOAD_DIR="${REPO_DIR}/payload"

ISO_PATH=""
MODE=""
TARGET=""
IMAGE_SIZE_MB=10240
BOOT_PART_MB=2048
PAYLOAD_PART_MB=256
OVERWRITE_CONFIG="false"
CLEAR_CACHE="false"
ASSUME_YES="false"
FORCE_FETCH_ISO="false"
SEED_CACHE_FROM=""

usage() {
    cat <<EOF
Usage:
  $0 --fetch-iso
  sudo $0 --image <path.img> [--size-mb 10240] [--iso <path.iso>] [--clear-cache] [--yes]
  sudo $0 --device </dev/sdX> [--iso <path.iso>] [--clear-cache] [--overwrite-config] [--yes]
  sudo $0 --update-payload </dev/sdX | path.img> [--overwrite-config]
  sudo $0 --update-config </dev/sdX | path.img>
  sudo $0 --clear-cache </dev/sdX | path.img> [--yes]

Options:
  --fetch-iso            Download & SHA-256 verify latest official Arch Linux ISO
  --image <path>         Build/update a flashable/QEMU-bootable GPT .img (sparse)
  --size-mb <MiB>        Total size for a new --image (default: 10240 MiB = 10 GiB)
  --device </dev/sdX>    Write/upgrade gWorker on a USB drive (preserves GWORK_CACHE!)
  --update-payload <tgt> Update ONLY Partition 2 (GWORKER) scripts & manifests
  --update-config <tgt>  Update ONLY presets (gworker.conf, apps.txt, packages.txt) on Partition 2
  --overwrite-config     Also overwrite existing gworker.conf on Partition 2
  --clear-cache [tgt]    Explicitly wipe Partition 3 (GWORK_CACHE)
  --iso <path>           Explicit ISO path (default: auto-fetches official Arch ISO)
  --seed-cache-from <p>  Pre-fill USB GWORK_CACHE from a VM .img or installrepo dir
  --yes                  Skip interactive confirmation prompt (used by gworker-imager GUI)
EOF
    exit 1
}

while (( $# > 0 )); do
    case "$1" in
        --fetch-iso)        FORCE_FETCH_ISO="true"; [[ -z "$MODE" ]] && MODE="fetch-iso"; shift ;;
        --image)            MODE="image"; TARGET="${2:-}"; shift 2 ;;
        --size-mb)          IMAGE_SIZE_MB="${2:-}"; shift 2 ;;
        --device)           MODE="device"; TARGET="${2:-}"; shift 2 ;;
        --update-payload)   MODE="update"; TARGET="${2:-}"; shift 2 ;;
        --update-config)    MODE="update-config"; TARGET="${2:-}"; shift 2 ;;
        --overwrite-config) OVERWRITE_CONFIG="true"; shift ;;
        --yes|-y)           ASSUME_YES="true"; shift ;;
        --clear-cache)
            CLEAR_CACHE="true"
            if [[ -z "$MODE" && -n "${2:-}" && "${2:-}" != --* ]]; then
                MODE="clear-cache"
                TARGET="$2"
                shift 2
            else
                shift
            fi
            ;;
        --iso)              ISO_PATH="${2:-}"; shift 2 ;;
        --seed-cache-from)  SEED_CACHE_FROM="${2:-}"; shift 2 ;;
        -h|--help)          usage ;;
        *)                  echo "[ERR] Unknown option: $1" >&2; usage ;;
    esac
done

[[ -n "$MODE" ]] || usage
[[ "$MODE" == "fetch-iso" || -n "$TARGET" ]] || usage

fetch_official_arch_iso() {
    mkdir -p "$OUT_DIR"
    local sums_file="${OUT_DIR}/archlinux-sha256sums.txt"
    echo "[INFO] Fetching official Arch Linux ISO checksum from ${OFFICIAL_SUMS_URL}..."
    curl -fsSL "$OFFICIAL_SUMS_URL" -o "$sums_file"

    local expected_line
    expected_line="$(grep -E '  archlinux-x86_64\.iso$' "$sums_file" | head -n1 || true)"
    [[ -n "$expected_line" ]] || { echo "[ERR] Could not find archlinux-x86_64.iso entry in sha256sums.txt" >&2; exit 1; }

    if [[ -s "$OFFICIAL_ISO_PATH" ]]; then
        echo "[INFO] Checking existing ${OFFICIAL_ISO_PATH} against latest official SHA-256..."
        if (cd "$OUT_DIR" && printf '%s\n' "$expected_line" | sha256sum -c - >/dev/null 2>&1); then
            echo "[ OK ] Official Arch Linux ISO is already up to date & verified: ${OFFICIAL_ISO_PATH}"
            return 0
        fi
        echo "[INFO] Newer official Arch Linux ISO available; downloading..."
    else
        echo "[INFO] Downloading latest official Arch Linux ISO from ${OFFICIAL_ISO_URL}..."
    fi

    local tmp_iso="${OFFICIAL_ISO_PATH}.tmp"
    curl -fL --progress-bar "$OFFICIAL_ISO_URL" -o "$tmp_iso"
    mv -f "$tmp_iso" "$OFFICIAL_ISO_PATH"

    echo "[INFO] Verifying SHA-256 checksum..."
    (cd "$OUT_DIR" && printf '%s\n' "$expected_line" | sha256sum -c -)
    if [[ -n "${SUDO_UID:-}" ]]; then
        chown "${SUDO_UID}:${SUDO_GID}" "$OFFICIAL_ISO_PATH" "$sums_file" 2>/dev/null || true
    fi
    echo "[ OK ] Official Arch Linux ISO verified: ${OFFICIAL_ISO_PATH}"
}

if [[ "$MODE" == "fetch-iso" ]]; then
    fetch_official_arch_iso
    exit 0
fi

(( EUID == 0 )) || { echo "[ERR] Please run with sudo." >&2; exit 1; }

for req in sfdisk wipefs mkfs.vfat mkfs.ext4 losetup mount umount cp sync lsblk blkid; do
    command -v "$req" >/dev/null 2>&1 || { echo "[ERR] Missing required tool: $req" >&2; exit 1; }
done

part_dev() {
    local dev="$1" num="$2"
    if [[ "$dev" =~ [0-9]$ ]]; then
        printf '%sp%s\n' "$dev" "$num"
    else
        printf '%s%s\n' "$dev" "$num"
    fi
}

LOOP_DEV=""
SEED_LOOP_DEV=""
TMP_MNT="$(mktemp -d /tmp/gworker-usb.XXXXXX)"
cleanup() {
    set +e
    umount "${TMP_MNT}/iso" 2>/dev/null
    umount "${TMP_MNT}/boot" 2>/dev/null
    umount "${TMP_MNT}/payload" 2>/dev/null
    umount "${TMP_MNT}/cache" 2>/dev/null
    umount "${TMP_MNT}/seed-cache" 2>/dev/null
    [[ -n "$SEED_LOOP_DEV" ]] && losetup -d "$SEED_LOOP_DEV" 2>/dev/null
    [[ -n "$LOOP_DEV" ]] && losetup -d "$LOOP_DEV" 2>/dev/null
    rm -rf "$TMP_MNT"
}
trap cleanup EXIT

mkdir -p "${TMP_MNT}/iso" "${TMP_MNT}/boot" "${TMP_MNT}/payload" "${TMP_MNT}/cache" "${TMP_MNT}/seed-cache"

sync_payload() {
    local dest="$1"
    local keep_cfg="$2"

    echo "[INFO] Syncing payload/ -> Partition 2 (GWORKER)..."
    if [[ "$keep_cfg" == "true" && -f "${dest}/gworker.conf" ]]; then
        cp "${dest}/gworker.conf" "${TMP_MNT}/gworker.conf.bak"
    fi

    # Copy all payload files cleanly (FAT32-safe), excluding template/local logs
    cp -r --no-preserve=ownership,mode "${PAYLOAD_DIR}/." "${dest}/"
    mkdir -p "${dest}/logs" "${dest}/offline-apps"
    if [[ ! -f "${dest}/gworker.conf" && -f "${dest}/gworker.conf.example" ]]; then
        cp "${dest}/gworker.conf.example" "${dest}/gworker.conf"
    fi
    rm -f "${dest}/gworker.conf.example"

    if [[ -f "${TMP_MNT}/gworker.conf.bak" ]]; then
        cp "${TMP_MNT}/gworker.conf.bak" "${dest}/gworker.conf"
        echo "[INFO] Preserved existing gworker.conf on USB."
    fi
}

populate_boot_partition() {
    local p1="$1"
    echo "[INFO] Extracting Arch ISO ($(basename "$ISO_PATH")) onto Partition 1 (GWORK_BOOT)..."
    mount -o loop,ro "$ISO_PATH" "${TMP_MNT}/iso"
    mount "$p1" "${TMP_MNT}/boot"

    # Verify Partition 1 is large enough for the ISO (older 1.5G sticks vs newer official ISOs)
    local iso_kb part_avail_kb
    iso_kb="$(du -sk "${TMP_MNT}/iso" | awk '{print $1}')"
    part_avail_kb="$(df -k --output=avail "${TMP_MNT}/boot" | tail -n1 | tr -dc '0-9')"
    if (( part_avail_kb < iso_kb + 32768 )); then
        echo "[ERR] Partition 1 (${part_avail_kb} KiB) is too small for ISO (${iso_kb} KiB)." >&2
        echo "      Re-run with --clear-cache once to resize Partition 1 to ${BOOT_PART_MB} MiB." >&2
        exit 1
    fi

    cp -r --no-preserve=ownership,mode "${TMP_MNT}/iso/." "${TMP_MNT}/boot/"

    # Inject gWorker live bootstrapper directly onto Partition 1 so unmodified
    # official Arch Linux ISOs auto-launch GWORKER/install.sh via `script=`!
    if [[ -f "$BOOTSTRAP_SCRIPT" ]]; then
        cp --no-preserve=ownership,mode "$BOOTSTRAP_SCRIPT" "${TMP_MNT}/boot/gworker-bootstrap.sh"
    fi

    # Fast 1-second systemd-boot timeout
    if [[ -f "${TMP_MNT}/boot/loader/loader.conf" ]]; then
        sed -i 's/^timeout .*/timeout 1/' "${TMP_MNT}/boot/loader/loader.conf"
    fi

    # Guarantee UEFI boot entries target LABEL=GWORK_BOOT, keep /run/archiso/bootmnt
    # mounted (copytoram=n prevents ArchISO from unmounting it on >=4GB RAM hosts!),
    # and auto-run gworker-bootstrap.sh.
    local boot_script_arg="copytoram=n script=/run/archiso/bootmnt/gworker-bootstrap.sh"
    if [[ -d "${TMP_MNT}/boot/loader/entries" ]]; then
        for entry in "${TMP_MNT}/boot/loader/entries/"*.conf; do
            [[ -f "$entry" ]] || continue
            sed -i -E 's/archisosearchuuid=[^ ]+/archisolabel=GWORK_BOOT/g; s/archisolabel=[^ ]+/archisolabel=GWORK_BOOT/g' "$entry"
            if grep -q '^options ' "$entry" && ! grep -q 'script=' "$entry"; then
                sed -i "s|^options \(.*\)|options \1 ${boot_script_arg}|" "$entry"
            fi
        done
    fi
    if [[ -f "${TMP_MNT}/boot/boot/grub/grub.cfg" ]]; then
        sed -i -E 's/archisosearchuuid=[^ ]+/archisolabel=GWORK_BOOT/g; s/archisolabel=[^ ]+/archisolabel=GWORK_BOOT/g' "${TMP_MNT}/boot/boot/grub/grub.cfg"
        if ! grep -q 'script=' "${TMP_MNT}/boot/boot/grub/grub.cfg"; then
            sed -i "s|archisolabel=GWORK_BOOT|archisolabel=GWORK_BOOT ${boot_script_arg}|g" "${TMP_MNT}/boot/boot/grub/grub.cfg"
        fi
    fi

    sync
    umount "${TMP_MNT}/boot"
    umount "${TMP_MNT}/iso"
}

init_cache_dirs() {
    local p3="$1"
    mount "$p3" "${TMP_MNT}/cache"
    mkdir -p "${TMP_MNT}/cache/installrepo/pkg" "${TMP_MNT}/cache/installrepo/apps"
    sync
    umount "${TMP_MNT}/cache"
}

seed_cache_partition() {
    local dest_p3="$1"
    local src="$2"
    [[ -n "$src" ]] || return 0
    if [[ ! -e "$src" ]]; then
        echo "[WARN] Seed cache source not found (${src}); skipping cache pre-fill."
        return 0
    fi

    local src_repo=""
    local mounted_seed="false"
    if [[ -d "$src" ]]; then
        if [[ -d "${src}/installrepo" ]]; then
            src_repo="${src}/installrepo"
        else
            src_repo="$src"
        fi
    elif [[ -f "$src" ]]; then
        SEED_LOOP_DEV="$(losetup --find --show --partscan --read-only "$src")"
        sleep 1
        local seed_p3
        seed_p3="$(part_dev "$SEED_LOOP_DEV" 3)"
        if [[ -b "$seed_p3" && "$(blkid -s LABEL -o value "$seed_p3" 2>/dev/null || true)" == "GWORK_CACHE" ]]; then
            mount -o ro "$seed_p3" "${TMP_MNT}/seed-cache"
            mounted_seed="true"
            src_repo="${TMP_MNT}/seed-cache/installrepo"
        else
            echo "[WARN] No GWORK_CACHE partition in ${src}; skipping cache pre-fill."
            losetup -d "$SEED_LOOP_DEV" 2>/dev/null || true
            SEED_LOOP_DEV=""
            return 0
        fi
    else
        echo "[WARN] Unsupported seed cache source: ${src}; skipping."
        return 0
    fi

    if [[ ! -d "$src_repo" ]]; then
        echo "[INFO] Seed cache source has no installrepo/ directory; nothing to copy."
    else
        local pkg_count app_count src_kb
        pkg_count="$(find "${src_repo}/pkg" -maxdepth 1 -type f 2>/dev/null | wc -l | xargs)"
        app_count="$(find "${src_repo}/apps" -maxdepth 2 -type f 2>/dev/null | wc -l | xargs)"
        if (( pkg_count == 0 && app_count == 0 )); then
            echo "[INFO] Seed GWORK_CACHE is empty; nothing to pre-fill."
        else
            src_kb="$(du -sk "$src_repo" | awk '{print $1}')"
            mount "$dest_p3" "${TMP_MNT}/cache"
            mkdir -p "${TMP_MNT}/cache/installrepo/pkg" "${TMP_MNT}/cache/installrepo/apps"
            local avail_kb
            avail_kb="$(df -k --output=avail "${TMP_MNT}/cache" | tail -n1 | tr -dc '0-9')"
            if (( avail_kb < src_kb + 32768 )); then
                echo "[WARN] USB GWORK_CACHE has $(( avail_kb / 1024 )) MiB free, need $(( src_kb / 1024 )) MiB; skipping cache pre-fill."
            else
                echo "[INFO] Pre-filling USB GWORK_CACHE from $(basename "$src") ($(( src_kb / 1024 )) MiB: ${pkg_count} Arch pkgs, ${app_count} apps)..."
                cp -ru --no-preserve=ownership "${src_repo}/." "${TMP_MNT}/cache/installrepo/"
                sync
                echo "[ OK ] Seeded USB GWORK_CACHE with $(( src_kb / 1024 )) MiB (${pkg_count} Arch pkgs, ${app_count} apps)."
            fi
            umount "${TMP_MNT}/cache"
        fi
    fi

    if [[ "$mounted_seed" == "true" ]]; then
        umount "${TMP_MNT}/seed-cache" 2>/dev/null || true
    fi
    if [[ -n "$SEED_LOOP_DEV" ]]; then
        losetup -d "$SEED_LOOP_DEV" 2>/dev/null || true
        SEED_LOOP_DEV=""
    fi
}

has_existing_gworker_3part() {
    local dev="$1"
    local p1 p2 p3 l1 l2 l3
    p1="$(part_dev "$dev" 1)"
    p2="$(part_dev "$dev" 2)"
    p3="$(part_dev "$dev" 3)"
    [[ -b "$p1" && -b "$p2" && -b "$p3" ]] || return 1
    l1="$(blkid -s LABEL -o value "$p1" 2>/dev/null || true)"
    l2="$(blkid -s LABEL -o value "$p2" 2>/dev/null || true)"
    l3="$(blkid -s LABEL -o value "$p3" 2>/dev/null || true)"
    [[ "$l1" == "GWORK_BOOT" && "$l2" == "GWORKER" && "$l3" == "GWORK_CACHE" ]]
}

# --- Mode: Standalone --clear-cache -------------------------------------------
if [[ "$MODE" == "clear-cache" ]]; then
    DEV="$TARGET"
    if [[ -f "$TARGET" ]]; then
        LOOP_DEV="$(losetup --find --show --partscan "$TARGET")"
        DEV="$LOOP_DEV"
        sleep 1
    fi
    [[ -b "$DEV" ]] || { echo "[ERR] Not a block device or image file: $TARGET" >&2; exit 1; }

    P3="$(part_dev "$DEV" 3)"
    [[ -b "$P3" && "$(blkid -s LABEL -o value "$P3" 2>/dev/null || true)" == "GWORK_CACHE" ]] || {
        echo "[ERR] No GWORK_CACHE partition (Partition 3) found on ${TARGET}." >&2
        exit 1
    }

    if [[ "$ASSUME_YES" != "true" ]]; then
        read -r -p "Clear ALL cached packages & apps in GWORK_CACHE (${P3})? [y/N]: " ans
        [[ "${ans,,}" == "y" || "${ans,,}" == "yes" ]] || { echo "Aborted."; exit 0; }
    fi

    umount "$P3" 2>/dev/null || true
    mount "$P3" "${TMP_MNT}/cache"
    rm -rf "${TMP_MNT}/cache/installrepo/pkg/"* "${TMP_MNT}/cache/installrepo/apps/"* 2>/dev/null || true
    mkdir -p "${TMP_MNT}/cache/installrepo/pkg" "${TMP_MNT}/cache/installrepo/apps"
    sync
    umount "${TMP_MNT}/cache"
    echo "[ OK ] Cleared GWORK_CACHE on ${TARGET}."
    exit 0
fi

# --- Mode: Update Presets / Config Files Only (Partition 2 GWORKER) -----------
if [[ "$MODE" == "update-config" ]]; then
    DEV="$TARGET"
    if [[ -f "$TARGET" ]]; then
        LOOP_DEV="$(losetup --find --show --partscan "$TARGET")"
        DEV="$LOOP_DEV"
        sleep 1
    fi
    [[ -b "$DEV" ]] || { echo "[ERR] Not a block device or image file: $TARGET" >&2; exit 1; }

    P2="$(part_dev "$DEV" 2)"
    [[ -b "$P2" && "$(blkid -s LABEL -o value "$P2" 2>/dev/null || true)" == "GWORKER" ]] || {
        echo "[ERR] No GWORKER partition (Partition 2) found on ${TARGET}." >&2
        exit 1
    }

    umount "$P2" 2>/dev/null || true
    mount "$P2" "${TMP_MNT}/payload"
    for cfg_file in gworker.conf apps.txt packages.txt; do
        if [[ -f "${PAYLOAD_DIR}/${cfg_file}" ]]; then
            cp --no-preserve=ownership,mode "${PAYLOAD_DIR}/${cfg_file}" "${TMP_MNT}/payload/${cfg_file}"
            echo "[INFO] Updated ${cfg_file} on Partition 2 (GWORKER)."
        elif [[ "$cfg_file" == "gworker.conf" && -f "${PAYLOAD_DIR}/gworker.conf.example" ]]; then
            cp --no-preserve=ownership,mode "${PAYLOAD_DIR}/gworker.conf.example" "${TMP_MNT}/payload/gworker.conf"
            echo "[INFO] Updated gworker.conf from template on Partition 2 (GWORKER)."
        fi
    done
    sync
    umount "${TMP_MNT}/payload"
    echo "[ OK ] Updated presets (gworker.conf, apps.txt, packages.txt) on ${TARGET} (Boot, scripts & GWORK_CACHE untouched)."
    exit 0
fi

# --- Mode: Update Payload Partition Only --------------------------------------
if [[ "$MODE" == "update" ]]; then
    DEV="$TARGET"
    if [[ -f "$TARGET" ]]; then
        LOOP_DEV="$(losetup --find --show --partscan "$TARGET")"
        DEV="$LOOP_DEV"
        sleep 1
    fi
    [[ -b "$DEV" ]] || { echo "[ERR] Not a block device or image file: $TARGET" >&2; exit 1; }

    P2="$(part_dev "$DEV" 2)"
    [[ -b "$P2" ]] || { echo "[ERR] Partition 2 not found on $DEV" >&2; exit 1; }

    umount "$P2" 2>/dev/null || true
    mount "$P2" "${TMP_MNT}/payload"
    KEEP_CFG="true"
    [[ "$OVERWRITE_CONFIG" == "true" ]] && KEEP_CFG="false"
    sync_payload "${TMP_MNT}/payload" "$KEEP_CFG"
    sync
    umount "${TMP_MNT}/payload"
    echo "[ OK ] Updated Partition 2 (GWORKER) on ${TARGET} (GWORK_CACHE untouched)."
    exit 0
fi

# --- Resolve Boot ISO (Prefer Official Arch ISO, Auto-Fetch if Missing) -------
if [[ "$FORCE_FETCH_ISO" == "true" ]]; then
    fetch_official_arch_iso
    ISO_PATH="$OFFICIAL_ISO_PATH"
elif [[ -z "$ISO_PATH" ]]; then
    if [[ -f "$OFFICIAL_ISO_PATH" ]]; then
        ISO_PATH="$OFFICIAL_ISO_PATH"
    else
        fetch_official_arch_iso
        ISO_PATH="$OFFICIAL_ISO_PATH"
    fi
fi

[[ -f "$ISO_PATH" ]] || {
    echo "[ERR] Boot ISO not found: ${ISO_PATH}" >&2
    exit 1
}

# --- Resolve Target Block Device (Image or Physical USB) ----------------------
DEV=""
if [[ "$MODE" == "image" ]]; then
    mkdir -p "$(dirname -- "$TARGET")"
    RECREATE_IMG="false"
    if [[ ! -f "$TARGET" || "$CLEAR_CACHE" == "true" ]]; then
        RECREATE_IMG="true"
    else
        CUR_BYTES="$(stat -c %s "$TARGET" 2>/dev/null || echo 0)"
        REQ_BYTES=$(( IMAGE_SIZE_MB * 1024 * 1024 ))
        if (( CUR_BYTES < REQ_BYTES )); then
            echo "[INFO] Existing image ($(( CUR_BYTES / 1024 / 1024 )) MiB) is smaller than requested ${IMAGE_SIZE_MB} MiB; recreating with GWORK_CACHE..."
            RECREATE_IMG="true"
        fi
    fi
    if [[ "$RECREATE_IMG" == "true" ]]; then
        rm -f "$TARGET"
        echo "[INFO] Creating ${IMAGE_SIZE_MB} MiB sparse image: ${TARGET}"
        truncate -s "${IMAGE_SIZE_MB}M" "$TARGET"
    else
        echo "[INFO] Reusing existing image: ${TARGET}"
    fi
    LOOP_DEV="$(losetup --find --show --partscan "$TARGET")"
    DEV="$LOOP_DEV"
    sleep 1
elif [[ "$MODE" == "device" ]]; then
    [[ -b "$TARGET" ]] || { echo "[ERR] Block device not found: $TARGET" >&2; exit 1; }

    # Refuse to overwrite the host OS root disk (strip Btrfs subvolume suffix like [/@])
    ROOT_SRC="$(findmnt -no SOURCE /)"
    ROOT_SRC="${ROOT_SRC%%\[*}"
    ROOT_DISK="/dev/$(lsblk -no PKNAME "$ROOT_SRC" | head -n1)"
    [[ "$TARGET" != "$ROOT_DISK" ]] || {
        echo "[ERR] Refusing to overwrite host root disk (${ROOT_DISK})!" >&2
        exit 1
    }

    DISK_INFO="$(lsblk -dno NAME,SIZE,TRAN,MODEL "$TARGET")"
    echo "=============================================================================="
    echo "  TARGET USB DEVICE: ${DISK_INFO}"
    echo "  BOOT ISO         : $(basename "$ISO_PATH")"
    if has_existing_gworker_3part "$TARGET" && [[ "$CLEAR_CACHE" == "false" ]]; then
        echo "  MODE             : UPGRADE (Partition 3 GWORK_CACHE will be PRESERVED)"
    else
        echo "  MODE             : FULL WRITE (ALL partitions on ${TARGET} will be ERASED)"
    fi
    echo "=============================================================================="
    if [[ "$ASSUME_YES" != "true" ]]; then
        read -r -p "Continue? [y/N]: " ans
        [[ "${ans,,}" == "y" || "${ans,,}" == "yes" ]] || { echo "Aborted."; exit 0; }
    fi

    # Unmount any auto-mounted partitions on the USB stick
    for m in $(lsblk -lnpo NAME "$TARGET" | tail -n +2); do
        umount "$m" 2>/dev/null || true
    done
    DEV="$TARGET"
fi

# --- Upgrade In-Place (Preserving Existing GWORK_CACHE) vs Fresh Partition ----
HAS_CACHE_PART="false"
if has_existing_gworker_3part "$DEV" && [[ "$CLEAR_CACHE" == "false" ]]; then
    echo "[INFO] Existing GWORK_CACHE partition found — preserving cached packages & apps!"
    P1="$(part_dev "$DEV" 1)"
    P2="$(part_dev "$DEV" 2)"
    P3="$(part_dev "$DEV" 3)"
    HAS_CACHE_PART="true"

    echo "[INFO] Reformatting Partition 1 (GWORK_BOOT) only..."
    mkfs.vfat -F32 -n GWORK_BOOT "$P1" >/dev/null
    populate_boot_partition "$P1"

    mount "$P2" "${TMP_MNT}/payload"
    KEEP_CFG="true"
    [[ "$OVERWRITE_CONFIG" == "true" ]] && KEEP_CFG="false"
    sync_payload "${TMP_MNT}/payload" "$KEEP_CFG"
    sync
    umount "${TMP_MNT}/payload"

    init_cache_dirs "$P3"
    if [[ "$MODE" == "device" && -n "$SEED_CACHE_FROM" ]]; then
        seed_cache_partition "$P3" "$SEED_CACHE_FROM"
    fi
else
    DEV_BYTES="$(lsblk -dbno SIZE "$DEV" | xargs)"
    DEV_MB=$(( DEV_BYTES / 1024 / 1024 ))

    wipefs -af "$DEV" >/dev/null 2>&1 || true
    if (( DEV_MB >= 4096 )); then
        echo "[INFO] Creating 3-partition GPT table on ${DEV} (${DEV_MB} MiB)..."
        sfdisk --wipe always "$DEV" >/dev/null <<EOF
label: gpt
size=${BOOT_PART_MB}M, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B, name="GWORK_BOOT"
size=${PAYLOAD_PART_MB}M, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7, name="GWORKER"
type=0FC63DAF-8483-4772-8E79-3D69D8477DE4, name="GWORK_CACHE"
EOF
        HAS_CACHE_PART="true"
    else
        echo "[INFO] Media is ${DEV_MB} MiB (< 4 GiB); creating 2-partition GPT table without GWORK_CACHE..."
        sfdisk --wipe always "$DEV" >/dev/null <<EOF
label: gpt
size=${BOOT_PART_MB}M, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B, name="GWORK_BOOT"
type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7, name="GWORKER"
EOF
    fi

    if command -v partprobe >/dev/null 2>&1; then
        partprobe "$DEV" || true
    fi
    udevadm settle || true
    sleep 2

    P1="$(part_dev "$DEV" 1)"
    P2="$(part_dev "$DEV" 2)"
    [[ -b "$P1" && -b "$P2" ]] || { echo "[ERR] Partitions failed to appear (${P1}, ${P2})." >&2; exit 1; }

    echo "[INFO] Formatting Partition 1 (GWORK_BOOT) and Partition 2 (GWORKER)..."
    mkfs.vfat -F32 -n GWORK_BOOT "$P1" >/dev/null
    mkfs.vfat -F32 -n GWORKER    "$P2" >/dev/null

    if [[ "$HAS_CACHE_PART" == "true" ]]; then
        P3="$(part_dev "$DEV" 3)"
        [[ -b "$P3" ]] || { echo "[ERR] Partition 3 (${P3}) failed to appear." >&2; exit 1; }
        echo "[INFO] Formatting Partition 3 (GWORK_CACHE, ext4)..."
        mkfs.ext4 -q -F -L GWORK_CACHE "$P3"
        init_cache_dirs "$P3"
        if [[ "$MODE" == "device" && -n "$SEED_CACHE_FROM" ]]; then
            seed_cache_partition "$P3" "$SEED_CACHE_FROM"
        fi
    fi

    populate_boot_partition "$P1"

    mount "$P2" "${TMP_MNT}/payload"
    sync_payload "${TMP_MNT}/payload" "false"
    sync
    umount "${TMP_MNT}/payload"
fi

# Restore ownership on image file if invoked via sudo
if [[ "$MODE" == "image" && -n "${SUDO_UID:-}" ]]; then
    chown "${SUDO_UID}:${SUDO_GID}" "$TARGET"
fi

echo ""
echo "[ OK ] gWorker bootable media ready: ${TARGET}"
echo "       Partition 1 (GWORK_BOOT) : Official Arch live ISO + gworker-bootstrap.sh"
echo "       Partition 2 (GWORKER)    : Editable gworker.conf, install.sh, packages.txt, apps.txt"
if [[ "$HAS_CACHE_PART" == "true" ]]; then
    echo "       Partition 3 (GWORK_CACHE): Persistent smart installrepo/ cache (preserved on future upgrades)"
fi
