"""Path resolution for running gworker-imager from source or inside an AppImage."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from gworker_imager.core.packages_manifest import load_extra_packages, save_extra_packages


@dataclass(frozen=True)
class ImagerPaths:
    repo_root: Path
    payload_dir: Path
    out_dir: Path
    make_usb_script: Path
    test_vm_script: Path
    official_iso_path: Path
    vm_usb_image_path: Path
    vm_target_disk: Path

    @property
    def gworker_conf(self) -> Path:
        return self.payload_dir / "gworker.conf"

    @property
    def gworker_conf_example(self) -> Path:
        return self.payload_dir / "gworker.conf.example"

    @property
    def apps_txt(self) -> Path:
        return self.payload_dir / "apps.txt"

    @property
    def packages_txt(self) -> Path:
        return self.payload_dir / "packages.txt"


def discover_paths(override_root: Path | None = None) -> ImagerPaths:
    """Locate the gWorker project root across source tree, env var, or AppImage."""
    candidates: list[Path] = []
    if override_root is not None:
        candidates.append(override_root)
    env_root = os.environ.get("GWORKER_ROOT", "").strip()
    if env_root:
        candidates.append(Path(env_root))
    appdir = os.environ.get("APPDIR", "").strip()
    if appdir:
        candidates.append(Path(appdir) / "usr" / "share" / "gworker")

    # Source tree: <repo>/imager/gworker_imager/core/paths.py -> parents[3]
    here = Path(__file__).resolve()
    if len(here.parents) >= 4:
        candidates.append(here.parents[3])
    candidates.append(Path.cwd())

    repo_root = here.parents[3] if len(here.parents) >= 4 else Path.cwd()
    for cand in candidates:
        payload_cand = cand / "payload"
        if (cand / "make-usb.sh").is_file() and (
            (payload_cand / "gworker.conf").is_file()
            or (payload_cand / "gworker.conf.example").is_file()
        ):
            repo_root = cand.resolve()
            break

    # When running from a read-only AppImage mount, stage a writable working copy
    # under ~/.cache/gworker-imager/workspace so gworker.conf edits & make-usb.sh work!
    appdir_resolved = str(Path(appdir).resolve()) if appdir else ""
    if appdir_resolved and str(repo_root).startswith(appdir_resolved):
        cache_base = Path.home() / ".cache" / "gworker-imager"
        ws = cache_base / "workspace"
        ws.mkdir(parents=True, exist_ok=True)
        for script_name in ("make-usb.sh", "test-vm.sh"):
            src = repo_root / script_name
            dst = ws / script_name
            if src.is_file():
                shutil.copy2(src, dst)
                dst.chmod(0o755)
        src_boot = repo_root / "boot"
        if src_boot.is_dir():
            shutil.copytree(src_boot, ws / "boot", dirs_exist_ok=True)
            boot_sh = ws / "boot" / "gworker-bootstrap.sh"
            if boot_sh.is_file():
                boot_sh.chmod(0o755)
        src_payload = repo_root / "payload"
        dst_payload = ws / "payload"
        if src_payload.is_dir():
            # Preserve user-edited config, apps.txt, and extra packages.txt entries across AppImage restarts
            preserved: dict[str, str] = {}
            for fname in ("gworker.conf", "apps.txt"):
                existing = dst_payload / fname
                if existing.is_file():
                    preserved[fname] = existing.read_text(encoding="utf-8")
            saved_extra_pkgs = load_extra_packages(dst_payload / "packages.txt")
            shutil.copytree(src_payload, dst_payload, dirs_exist_ok=True)
            for fname, content in preserved.items():
                (dst_payload / fname).write_text(content, encoding="utf-8")
            if saved_extra_pkgs:
                save_extra_packages(dst_payload / "packages.txt", saved_extra_pkgs)
        repo_root = ws

    # Auto-seed payload/gworker.conf from gworker.conf.example on fresh clones / AppImage runs
    payload_dir = repo_root / "payload"
    conf_file = payload_dir / "gworker.conf"
    example_file = payload_dir / "gworker.conf.example"
    if not conf_file.is_file() and example_file.is_file():
        try:
            shutil.copy2(example_file, conf_file)
        except OSError:
            pass

    writable_out = repo_root / "out"
    writable_vm = repo_root / "build" / "vm"

    return ImagerPaths(
        repo_root=repo_root,
        payload_dir=payload_dir,
        out_dir=writable_out,
        make_usb_script=repo_root / "make-usb.sh",
        test_vm_script=repo_root / "test-vm.sh",
        official_iso_path=writable_out / "archlinux-x86_64.iso",
        vm_usb_image_path=writable_out / "gworker-usb.img",
        vm_target_disk=writable_vm / "gworker-target.qcow2",
    )
