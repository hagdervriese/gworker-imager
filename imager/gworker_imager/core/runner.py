"""Command builders, VM prerequisite checks, and pkexec subprocess helpers."""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from gworker_imager.core.paths import ImagerPaths


@dataclass(frozen=True)
class VmCapabilities:
    has_qemu: bool
    has_ovmf: bool
    has_kvm: bool
    missing_hint: str

    @property
    def ready(self) -> bool:
        return self.has_qemu and self.has_ovmf


@dataclass(frozen=True)
class VmCacheInfo:
    image_exists: bool
    image_mib: int
    has_cache_partition: bool
    cached_items: int
    used_mib: int

    @property
    def has_cached_data(self) -> bool:
        return self.has_cache_partition and self.cached_items > 0


def inspect_vm_image_cache(img_path: Path) -> VmCacheInfo:
    """Inspect a GPT VM .img without root to detect GWORK_CACHE and cached items."""
    if not img_path.is_file():
        return VmCacheInfo(False, 0, False, 0, 0)
    try:
        img_mib = img_path.stat().st_size // (1024 * 1024)
        with img_path.open("rb") as fh:
            fh.seek(512)
            hdr = fh.read(92)
            if len(hdr) < 92 or hdr[0:8] != b"EFI PART":
                return VmCacheInfo(True, img_mib, False, 0, 0)
            part_lba = struct.unpack_from("<Q", hdr, 72)[0]
            num_entries = min(struct.unpack_from("<I", hdr, 80)[0], 128)
            entry_size = struct.unpack_from("<I", hdr, 84)[0]
            if entry_size < 128 or entry_size > 4096:
                return VmCacheInfo(True, img_mib, False, 0, 0)

            cache_first_lba = 0
            fh.seek(part_lba * 512)
            for _ in range(num_entries):
                ent = fh.read(entry_size)
                if len(ent) < 128:
                    break
                first_lba = struct.unpack_from("<Q", ent, 32)[0]
                if first_lba == 0:
                    continue
                name = ent[56:128].decode("utf-16le", errors="ignore").rstrip("\x00")
                if name == "GWORK_CACHE":
                    cache_first_lba = first_lba
                    break

            if cache_first_lba == 0:
                return VmCacheInfo(True, img_mib, False, 0, 0)

            fh.seek(cache_first_lba * 512 + 1024)
            sb = fh.read(384)
            if len(sb) < 136 or struct.unpack_from("<H", sb, 56)[0] != 0xEF53:
                return VmCacheInfo(True, img_mib, True, 0, 0)

            inodes_count = struct.unpack_from("<I", sb, 0)[0]
            blocks_lo = struct.unpack_from("<I", sb, 4)[0]
            free_blocks_lo = struct.unpack_from("<I", sb, 12)[0]
            free_inodes = struct.unpack_from("<I", sb, 16)[0]
            log_block_size = struct.unpack_from("<I", sb, 24)[0]
            blocks_hi = struct.unpack_from("<I", sb, 336)[0] if len(sb) >= 348 else 0
            free_blocks_hi = struct.unpack_from("<I", sb, 344)[0] if len(sb) >= 348 else 0

            total_blocks = (blocks_hi << 32) | blocks_lo
            free_blocks = (free_blocks_hi << 32) | free_blocks_lo
            block_size = 1024 << min(log_block_size, 6)
            used_inodes = max(0, inodes_count - free_inodes)
            # Empty GWORK_CACHE has 11 reserved ext4 inodes + installrepo + pkg + apps = 14
            cached_items = max(0, used_inodes - 14)
            used_mib = (
                max(1, ((total_blocks - free_blocks) * block_size) // (1024 * 1024))
                if cached_items > 0 and total_blocks >= free_blocks
                else 0
            )
            return VmCacheInfo(True, img_mib, True, cached_items, used_mib)
    except OSError:
        return VmCacheInfo(True, 0, False, 0, 0)


def check_vm_capabilities() -> VmCapabilities:
    has_qemu = shutil.which("qemu-system-x86_64") is not None
    ovmf_candidates = [
        "/usr/share/edk2/x64/OVMF_CODE.4m.fd",
        "/usr/share/OVMF/OVMF_CODE_4M.fd",
        "/usr/share/OVMF/OVMF_CODE.fd",
    ]
    has_ovmf = any(Path(p).is_file() for p in ovmf_candidates)
    has_kvm = os.access("/dev/kvm", os.R_OK | os.W_OK)

    missing: list[str] = []
    if not has_qemu:
        missing.append("qemu-system-x86_64")
    if not has_ovmf:
        missing.append("OVMF/edk2-ovmf")
    hint = ""
    if missing:
        hint = (
            f"Missing {', '.join(missing)}. "
            "Arch: `sudo pacman -S qemu-desktop edk2-ovmf` | Ubuntu: `sudo apt install qemu-system-x86 ovmf`"
        )
    return VmCapabilities(has_qemu=has_qemu, has_ovmf=has_ovmf, has_kvm=has_kvm, missing_hint=hint)


def build_make_usb_cmd(
    paths: ImagerPaths,
    mode: str,
    target: str,
    *,
    iso_path: Path | None = None,
    clear_cache: bool = False,
    overwrite_config: bool = True,
    image_size_mb: int = 10240,
    seed_cache_from: Path | None = None,
    use_pkexec: bool = True,
) -> list[str]:
    """Construct the exact make-usb.sh command line (single source of truth)."""
    cmd: list[str] = []
    if use_pkexec and os.geteuid() != 0:
        cmd.append("pkexec")

    cmd.append(str(paths.make_usb_script))

    if mode == "device":
        cmd += ["--device", target, "--yes"]
        if iso_path:
            cmd += ["--iso", str(iso_path)]
        if clear_cache:
            cmd.append("--clear-cache")
        if overwrite_config:
            cmd.append("--overwrite-config")
        if seed_cache_from:
            cmd += ["--seed-cache-from", str(seed_cache_from)]
    elif mode == "update-payload":
        cmd += ["--update-payload", target]
        if overwrite_config:
            cmd.append("--overwrite-config")
    elif mode == "update-config":
        cmd += ["--update-config", target]
    elif mode == "clear-cache":
        cmd += ["--clear-cache", target, "--yes"]
    elif mode == "image":
        cmd += ["--image", target, "--size-mb", str(image_size_mb), "--yes"]
        if iso_path:
            cmd += ["--iso", str(iso_path)]
        if clear_cache:
            cmd.append("--clear-cache")
        if overwrite_config:
            cmd.append("--overwrite-config")
    else:
        raise ValueError(f"Unsupported make-usb mode: {mode}")

    return cmd


def build_vm_cmd(paths: ImagerPaths, action: str) -> list[str]:
    cmd = [str(paths.test_vm_script)]
    if action == "boot-disk":
        cmd.append("--boot-disk")
    elif action == "reset-and-install":
        cmd.append("--reset-disk")
    elif action == "install":
        pass
    else:
        raise ValueError(f"Unsupported VM action: {action}")
    return cmd


def run_streaming_command(
    cmd: list[str],
    on_line: Callable[[str], None],
    cancel_event: threading.Event | None = None,
    cwd: Path | None = None,
) -> int:
    """Execute a subprocess and stream combined stdout/stderr lines live."""
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            if cancel_event and cancel_event.is_set():
                proc.terminate()
                break
            on_line(line.rstrip("\n"))
    finally:
        proc.stdout.close()
    return proc.wait()
