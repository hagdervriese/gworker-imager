#!/usr/bin/env bash
# ==============================================================================
# gWorker — Local QEMU/KVM UEFI Test Harness
# ==============================================================================
# Boots out/gworker-usb.img against a disposable 40 GiB virtual disk so you can
# verify the entire unattended installation, GRUB boot, SSH, KRDP, and Portainer
# locally before flashing real hardware.
#
# Usage:
#   ./test-vm.sh                 # Boot USB installer + virtual target disk
#   ./test-vm.sh --boot-disk     # Boot ONLY the installed virtual target disk
#   ./test-vm.sh --reset-disk    # Delete & recreate the virtual target disk
# ==============================================================================
set -Eeuo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
USB_IMG="${REPO_DIR}/out/gworker-usb.img"
VM_DIR="${REPO_DIR}/build/vm"
TARGET_DISK="${VM_DIR}/gworker-target.qcow2"
OVMF_VARS="${VM_DIR}/OVMF_VARS.fd"

BOOT_ONLY_DISK="false"
RESET_DISK="false"
RAM_MB=4096
CPUS=4

while (( $# > 0 )); do
    case "$1" in
        --boot-disk)  BOOT_ONLY_DISK="true"; shift ;;
        --reset-disk) RESET_DISK="true"; shift ;;
        --ram)        RAM_MB="${2:-4096}"; shift 2 ;;
        --cpus)       CPUS="${2:-4}"; shift 2 ;;
        *)            echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

command -v qemu-system-x86_64 >/dev/null 2>&1 || { echo "[ERR] qemu-system-x86_64 not found." >&2; exit 1; }
mkdir -p "$VM_DIR"

# Locate OVMF UEFI firmware on Ubuntu/Debian/Arch
OVMF_CODE=""
OVMF_VARS_SRC=""
for pair in \
    "/usr/share/OVMF/OVMF_CODE_4M.fd:/usr/share/OVMF/OVMF_VARS_4M.fd" \
    "/usr/share/OVMF/OVMF_CODE.fd:/usr/share/OVMF/OVMF_VARS.fd" \
    "/usr/share/edk2/x64/OVMF_CODE.4m.fd:/usr/share/edk2/x64/OVMF_VARS.4m.fd"
do
    c="${pair%%:*}"
    v="${pair##*:}"
    if [[ -f "$c" && -f "$v" ]]; then
        OVMF_CODE="$c"
        OVMF_VARS_SRC="$v"
        break
    fi
done

[[ -n "$OVMF_CODE" ]] || {
    echo "[ERR] OVMF UEFI firmware not found. Install it on Ubuntu with: sudo apt install ovmf" >&2
    exit 1
}

if [[ "$RESET_DISK" == "true" ]]; then
    rm -f "$TARGET_DISK" "$OVMF_VARS"
fi

if [[ ! -f "$TARGET_DISK" ]]; then
    echo "[INFO] Creating 40 GiB virtual target disk: ${TARGET_DISK}"
    qemu-img create -f qcow2 "$TARGET_DISK" 40G >/dev/null
fi
if [[ ! -f "$OVMF_VARS" ]]; then
    cp "$OVMF_VARS_SRC" "$OVMF_VARS"
elif [[ "$(stat -c%s "$OVMF_VARS")" != "$(stat -c%s "$OVMF_VARS_SRC")" ]]; then
    echo "[INFO] OVMF_VARS size changed across hosts; refreshing ${OVMF_VARS}..."
    cp "$OVMF_VARS_SRC" "$OVMF_VARS"
fi

GUEST_RDP_PORT="$(awk -F= '/^RDP_PORT=/{gsub(/["'\'' \r]/,"",$2); print $2; exit}' "${REPO_DIR}/payload/gworker.conf" 2>/dev/null || true)"
[[ "$GUEST_RDP_PORT" =~ ^[0-9]+$ ]] || GUEST_RDP_PORT=3389
HOST_RDP_PORT="$GUEST_RDP_PORT"
[[ "$HOST_RDP_PORT" == "3389" ]] && HOST_RDP_PORT=3390

DISK_BOOTINDEX=1
[[ "$BOOT_ONLY_DISK" == "false" ]] && DISK_BOOTINDEX=2

QEMU_ARGS=(
    -machine q35
    -m "$RAM_MB"
    -smp "$CPUS"
    -drive "if=pflash,format=raw,readonly=on,file=${OVMF_CODE}"
    -drive "if=pflash,format=raw,file=${OVMF_VARS}"
    -drive "id=disk0,file=${TARGET_DISK},if=none,format=qcow2"
    -device "virtio-blk-pci,drive=disk0,bootindex=${DISK_BOOTINDEX}"
    -device qemu-xhci,id=xhci
    -netdev "user,id=net0,hostfwd=tcp::2222-:22,hostfwd=tcp::${HOST_RDP_PORT}-:${GUEST_RDP_PORT},hostfwd=tcp::9444-:9443"
    -device "virtio-net-pci,netdev=net0,romfile="
    -vga virtio
    -display default,show-cursor=on
)

if [[ -w /dev/kvm ]]; then
    QEMU_ARGS+=(-enable-kvm -cpu host)
else
    QEMU_ARGS+=(-cpu max)
fi

if [[ "$BOOT_ONLY_DISK" == "false" ]]; then
    [[ -f "$USB_IMG" ]] || {
        echo "[ERR] USB image not found: ${USB_IMG}" >&2
        echo "      Build it first with: sudo ./make-usb.sh --image out/gworker-usb.img (or via ./run-imager.sh)" >&2
        exit 1
    }
    QEMU_ARGS+=(
        -drive "id=usbstick,file=${USB_IMG},format=raw,if=none"
        -device usb-storage,drive=usbstick,bootindex=1
    )
    echo "[INFO] Booting gWorker USB installer against ${TARGET_DISK}..."
else
    echo "[INFO] Booting installed gWorker VM disk..."
    echo "       SSH:       ssh -p 2222 <user>@127.0.0.1"
    echo "       Remmina:   127.0.0.1:${HOST_RDP_PORT} (RDP -> guest:${GUEST_RDP_PORT})"
    echo "       Portainer: https://127.0.0.1:9444"
fi

exec qemu-system-x86_64 "${QEMU_ARGS[@]}"
