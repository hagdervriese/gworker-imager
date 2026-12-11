#!/usr/bin/env bash
# ==============================================================================
# gWorker Installer — Disk Detection, UEFI Partitioning & Btrfs Subvolumes
# ==============================================================================

[[ -n "${_GWORKER_DISK_LOADED:-}" ]] && return 0
_GWORKER_DISK_LOADED=1

RESOLVED_DISK=""
RESOLVED_DISK_MODEL=""
RESOLVED_DISK_SIZE_HUMAN=""
RESOLVED_DISK_SIZE_GIB=0
EFFECTIVE_ROOT_SIZE_GB=0

PART_EFI=""
PART_ROOT=""
PART_HOME=""

# Returns partition path for disk + partition number (handles nvme/mmcblk vs sd/vd)
part_dev() {
    local disk="$1"
    local num="$2"
    if [[ "$disk" =~ [0-9]$ ]]; then
        printf '%sp%s\n' "$disk" "$num"
    else
        printf '%s%s\n' "$disk" "$num"
    fi
}

# Identify parent disks of the running live USB so we NEVER wipe them
get_protected_disks() {
    local src pkname
    for src in /run/archiso/bootmnt /run/gworker /run/gworker-cache; do
        if mountpoint -q "$src" 2>/dev/null; then
            local mnt_dev
            mnt_dev="$(findmnt -no SOURCE "$src")"
            mnt_dev="${mnt_dev%%\[*}"
            pkname="$(lsblk -no PKNAME "$mnt_dev" 2>/dev/null | head -n1 || true)"
            [[ -n "$pkname" ]] && printf '/dev/%s\n' "$pkname"
        fi
    done | sort -u
}

resolve_target_disk() {
    section "Target Disk Detection"

    local -a protected=()
    mapfile -t protected < <(get_protected_disks)
    if (( ${#protected[@]} > 0 )); then
        info "Protected boot media (excluded): ${protected[*]}"
    fi

    if [[ "${TARGET_DISK}" != "auto" ]]; then
        [[ -b "${TARGET_DISK}" ]] || die "Configured TARGET_DISK does not exist: ${TARGET_DISK}"
        local p
        for p in "${protected[@]}"; do
            [[ "$TARGET_DISK" == "$p" ]] && die "Refusing to wipe TARGET_DISK='${TARGET_DISK}' because it is the active boot USB!"
        done
        RESOLVED_DISK="$TARGET_DISK"
    else
        local -a candidates=()
        local name type tran rm
        while read -r name type tran rm; do
            [[ "$type" == "disk" ]] || continue
            [[ "$tran" == "usb" ]] && continue
            [[ "$rm" == "1" ]] && continue
            local skip=0 p
            for p in "${protected[@]}"; do
                [[ "$name" == "$p" ]] && skip=1
            done
            (( skip == 0 )) && candidates+=("$name")
        done < <(lsblk -dpno NAME,TYPE,TRAN,RM)

        if (( ${#candidates[@]} == 0 )); then
            err "No internal non-USB disks detected."
            lsblk -o NAME,SIZE,TYPE,TRAN,MODEL
            die "Set TARGET_DISK explicitly in gworker.conf and retry."
        elif (( ${#candidates[@]} > 1 )); then
            err "Multiple internal disks found: ${candidates[*]}"
            lsblk -o NAME,SIZE,TYPE,TRAN,MODEL
            die "Ambiguous TARGET_DISK='auto'. Set TARGET_DISK explicitly in gworker.conf."
        fi
        RESOLVED_DISK="${candidates[0]}"
    fi

    RESOLVED_DISK_MODEL="$(lsblk -dno MODEL "$RESOLVED_DISK" | xargs)"
    [[ -z "$RESOLVED_DISK_MODEL" ]] && RESOLVED_DISK_MODEL="Unknown Model"
    RESOLVED_DISK_SIZE_HUMAN="$(lsblk -dno SIZE "$RESOLVED_DISK" | xargs)"
    local bytes
    bytes="$(lsblk -dbno SIZE "$RESOLVED_DISK" | xargs)"
    RESOLVED_DISK_SIZE_GIB=$(( bytes / 1024 / 1024 / 1024 ))

    (( RESOLVED_DISK_SIZE_GIB >= 25 )) \
        || die "Target disk ${RESOLVED_DISK} is too small (${RESOLVED_DISK_SIZE_GIB} GiB; need at least 25 GiB)."

    # Automatically adapt root partition size on smaller test disks (e.g. QEMU VMs)
    if (( RESOLVED_DISK_SIZE_GIB <= ROOT_SIZE_GB + 10 )); then
        EFFECTIVE_ROOT_SIZE_GB=$(( (RESOLVED_DISK_SIZE_GIB - 2) * 65 / 100 ))
        (( EFFECTIVE_ROOT_SIZE_GB < 18 )) && EFFECTIVE_ROOT_SIZE_GB=18
        warn "Disk is ${RESOLVED_DISK_SIZE_GIB} GiB; adjusting '/' partition from ${ROOT_SIZE_GB} GiB to ${EFFECTIVE_ROOT_SIZE_GB} GiB so '/home' has room."
    else
        EFFECTIVE_ROOT_SIZE_GB="$ROOT_SIZE_GB"
    fi

    ok "Target disk: ${RESOLVED_DISK} (${RESOLVED_DISK_MODEL}, ${RESOLVED_DISK_SIZE_HUMAN})"
}

partition_and_mount_disk() {
    section "Partitioning & Mounting ${RESOLVED_DISK}"

    # Ensure nothing on target disk is mounted
    umount -R /mnt >/dev/null 2>&1 || true
    swapoff -a >/dev/null 2>&1 || true

    if [[ "${PRESERVE_HOME}" == "true" ]]; then
        info "PRESERVE_HOME=true — locating existing gWorker partitions..."
        PART_EFI="$(lsblk -lnpo PATH,PARTLABEL "$RESOLVED_DISK" | awk '$2=="GWORKER_EFI"{print $1; exit}')"
        PART_ROOT="$(lsblk -lnpo PATH,PARTLABEL "$RESOLVED_DISK" | awk '$2=="GWORKER_ROOT"{print $1; exit}')"
        PART_HOME="$(lsblk -lnpo PATH,PARTLABEL "$RESOLVED_DISK" | awk '$2=="GWORKER_HOME"{print $1; exit}')"

        [[ -b "$PART_EFI" && -b "$PART_ROOT" && -b "$PART_HOME" ]] \
            || die "PRESERVE_HOME=true requires existing GWORKER_EFI, GWORKER_ROOT, and GWORKER_HOME partitions on ${RESOLVED_DISK}."

        ok "Found existing partitions: EFI=${PART_EFI}, ROOT=${PART_ROOT}, HOME=${PART_HOME} (preserved)"
        info "Formatting ONLY EFI (${PART_EFI}) and ROOT (${PART_ROOT})..."
        mkfs.fat -F32 -n GWORKER_EFI "$PART_EFI"
        mkfs.btrfs -f -L GWORKER_ROOT "$PART_ROOT"
    else
        info "Wiping partition table and creating fresh UEFI GPT layout on ${RESOLVED_DISK}..."
        wipefs -af "$RESOLVED_DISK"
        sgdisk --zap-all "$RESOLVED_DISK"

        # Partition 1: 1 GiB EFI System Partition (/boot)
        sgdisk -n 1:0:+1G -t 1:ef00 -c 1:GWORKER_EFI "$RESOLVED_DISK"
        # Partition 2: ROOT_SIZE_GB Btrfs System Partition (/)
        sgdisk -n 2:0:+"${EFFECTIVE_ROOT_SIZE_GB}G" -t 2:8300 -c 2:GWORKER_ROOT "$RESOLVED_DISK"
        # Partition 3: Remaining space User Data Partition (/home)
        sgdisk -n 3:0:0 -t 3:8302 -c 3:GWORKER_HOME "$RESOLVED_DISK"

        partprobe "$RESOLVED_DISK"
        udevadm settle
        sleep 2

        PART_EFI="$(part_dev "$RESOLVED_DISK" 1)"
        PART_ROOT="$(part_dev "$RESOLVED_DISK" 2)"
        PART_HOME="$(part_dev "$RESOLVED_DISK" 3)"

        [[ -b "$PART_EFI" && -b "$PART_ROOT" && -b "$PART_HOME" ]] \
            || die "Expected partitions not found after sgdisk (${PART_EFI}, ${PART_ROOT}, ${PART_HOME})."

        info "Formatting ${PART_EFI} (FAT32), ${PART_ROOT} (Btrfs), and ${PART_HOME} (${HOME_FS})..."
        mkfs.fat -F32 -n GWORKER_EFI "$PART_EFI"
        mkfs.btrfs -f -L GWORKER_ROOT "$PART_ROOT"

        if [[ "${HOME_FS}" == "btrfs" ]]; then
            mkfs.btrfs -f -L GWORKER_HOME "$PART_HOME"
        else
            mkfs.ext4 -F -L GWORKER_HOME "$PART_HOME"
        fi
    fi

    # Create Btrfs subvolumes on ROOT for clean Snapper rollbacks
    info "Creating Btrfs subvolumes (@, @snapshots, @var_log, @var_cache_pacman_pkg)..."
    mount "$PART_ROOT" /mnt
    btrfs subvolume create /mnt/@
    btrfs subvolume create /mnt/@snapshots
    btrfs subvolume create /mnt/@var_log
    btrfs subvolume create /mnt/@var_cache_pacman_pkg
    umount /mnt

    # Mount target hierarchy
    local btrfs_opts="noatime,compress=zstd:1,space_cache=v2"
    mount -o "${btrfs_opts},subvol=@" "$PART_ROOT" /mnt

    mkdir -p /mnt/{boot,home,.snapshots,var/log,var/cache/pacman/pkg}
    mount -o "${btrfs_opts},subvol=@snapshots" "$PART_ROOT" /mnt/.snapshots
    mount -o "${btrfs_opts},subvol=@var_log" "$PART_ROOT" /mnt/var/log
    mount -o "${btrfs_opts},subvol=@var_cache_pacman_pkg" "$PART_ROOT" /mnt/var/cache/pacman/pkg
    mount -o umask=0077 "$PART_EFI" /mnt/boot
    mount "$PART_HOME" /mnt/home

    ok "Target filesystems mounted under /mnt."
}
