"""Safe removable USB drive discovery via lsblk (never lists internal OS disks)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class UsbDevice:
    path: str
    model: str
    vendor: str
    size_bytes: int
    has_gwork_boot: bool
    has_gworker_payload: bool
    has_gwork_cache: bool
    cache_size_bytes: int
    payload_mountpoint: str

    @property
    def size_gib(self) -> float:
        return self.size_bytes / (1024 ** 3)

    @property
    def is_gworker_stick(self) -> bool:
        return self.has_gwork_boot and self.has_gworker_payload

    @property
    def display_label(self) -> str:
        name = " ".join(p for p in (self.vendor, self.model) if p).strip() or "USB Drive"
        tags: list[str] = []
        if self.is_gworker_stick:
            tags.append("gWorker USB")
        if self.has_gwork_cache:
            tags.append(f"GWORK_CACHE {self.cache_size_bytes / (1024**3):.1f} GiB")
        tag_str = f"  [{', '.join(tags)}]" if tags else ""
        return f"{self.path} — {name} ({self.size_gib:.1f} GiB){tag_str}"


def _contains_protected_mount(node: dict) -> bool:
    protected = {"/", "/boot", "/boot/efi", "/home", "/var"}
    mp = node.get("mountpoint")
    if mp in protected:
        return True
    for m in node.get("mountpoints") or []:
        if m in protected:
            return True
    for child in node.get("children") or []:
        if _contains_protected_mount(child):
            return True
    return False


def parse_lsblk_usb_devices(raw_json: str) -> list[UsbDevice]:
    """Parse `lsblk -J -b ...` JSON into safe removable USB devices only."""
    data = json.loads(raw_json)
    devices: list[UsbDevice] = []
    for blk in data.get("blockdevices") or []:
        if blk.get("type") != "disk":
            continue
        tran = str(blk.get("tran") or "").lower()
        rm = blk.get("rm") in (True, 1, "1")
        if tran != "usb" and not rm:
            continue
        if _contains_protected_mount(blk):
            continue

        path = str(blk.get("path") or f"/dev/{blk.get('name', '')}")
        size_bytes = int(blk.get("size") or 0)
        if size_bytes <= 0:
            continue

        has_boot = False
        has_payload = False
        has_cache = False
        cache_bytes = 0
        payload_mp = ""

        for child in blk.get("children") or []:
            label = str(child.get("label") or child.get("partlabel") or "")
            if label == "GWORK_BOOT":
                has_boot = True
            elif label == "GWORKER":
                has_payload = True
                mp = child.get("mountpoint")
                if not mp and child.get("mountpoints"):
                    mp = next((m for m in child["mountpoints"] if m), "")
                payload_mp = str(mp or "")
            elif label == "GWORK_CACHE":
                has_cache = True
                cache_bytes = int(child.get("size") or 0)

        devices.append(
            UsbDevice(
                path=path,
                model=str(blk.get("model") or "").strip(),
                vendor=str(blk.get("vendor") or "").strip(),
                size_bytes=size_bytes,
                has_gwork_boot=has_boot,
                has_gworker_payload=has_payload,
                has_gwork_cache=has_cache,
                cache_size_bytes=cache_bytes,
                payload_mountpoint=payload_mp,
            )
        )
    return devices


def list_usb_devices() -> list[UsbDevice]:
    """Query lsblk for safe removable USB drives."""
    proc = subprocess.run(
        [
            "lsblk",
            "-J",
            "-b",
            "-o",
            "NAME,PATH,SIZE,TRAN,RM,TYPE,MODEL,VENDOR,LABEL,PARTLABEL,MOUNTPOINT",
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    return parse_lsblk_usb_devices(proc.stdout)


def find_mounted_gworker_conf(dev: UsbDevice) -> Path | None:
    if not dev.payload_mountpoint:
        return None
    candidate = Path(dev.payload_mountpoint) / "gworker.conf"
    return candidate if candidate.is_file() else None


def write_presets_to_mounted_stick(dev: UsbDevice, payload_dir: Path) -> Path | None:
    """Directly update gworker.conf, apps.txt & packages.txt on an already-mounted writable GWORKER partition.

    Returns the mountpoint Path on success, or None if the stick is not mounted/writable
    (so the caller can fall back to `pkexec make-usb.sh --update-config`).
    """
    if not dev.has_gworker_payload or not dev.payload_mountpoint:
        return None
    mp = Path(dev.payload_mountpoint)
    if not mp.is_dir() or not os.access(mp, os.W_OK):
        return None
    try:
        for fname in ("gworker.conf", "apps.txt", "packages.txt"):
            src = payload_dir / fname
            if src.is_file():
                shutil.copyfile(src, mp / fname)
        if hasattr(os, "sync"):
            os.sync()
        return mp
    except OSError:
        return None
