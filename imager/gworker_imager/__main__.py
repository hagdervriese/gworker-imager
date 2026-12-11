"""Entrypoint for gWorker Imager (GUI default, plus lightweight CLI helpers)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from gworker_imager import __version__
from gworker_imager.core.config import load_config, validate_config
from gworker_imager.core.iso import ensure_official_arch_iso
from gworker_imager.core.paths import discover_paths
from gworker_imager.core.runner import check_vm_capabilities
from gworker_imager.core.usb import list_usb_devices


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="gworker-imager",
        description="Guided USB Media Creator & VM Preview Wizard for gWorker Arch Linux.",
    )
    parser.add_argument("--version", action="version", version=f"gworker-imager {__version__}")
    parser.add_argument("--root", type=Path, default=None, help="Override gWorker repository path")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("gui", help="Launch the Qt 6 wizard (default)")
    sub.add_parser("list-usb", help="List detected removable USB drives")
    sub.add_parser("check", help="Validate gworker.conf and check VM/ISO readiness")
    sub.add_parser("fetch-iso", help="Download and SHA-256 verify latest official Arch Linux ISO")

    args = parser.parse_args(argv)
    paths = discover_paths(args.root)

    if args.command == "list-usb":
        devices = list_usb_devices()
        if not devices:
            print("No removable USB drives detected.")
            return 0
        for d in devices:
            print(d.display_label)
        return 0

    if args.command == "check":
        cfg = load_config(paths.gworker_conf)
        errs = validate_config(cfg)
        vm = check_vm_capabilities()
        print(f"Repo root : {paths.repo_root}")
        print(f"Arch ISO  : {'present' if paths.official_iso_path.is_file() else 'not downloaded yet'} ({paths.official_iso_path})")
        print(f"VM ready  : {vm.ready} (KVM={vm.has_kvm}) {vm.missing_hint}")
        if errs:
            print("Config validation errors:")
            for e in errs:
                print(f"  - {e}")
            return 1
        print("Config    : valid")
        return 0

    if args.command == "fetch-iso":
        def _cb(done: int, total: int, msg: str) -> None:
            sys.stdout.write(f"\r{msg}    ")
            sys.stdout.flush()

        ensure_official_arch_iso(paths.official_iso_path, progress_cb=_cb)
        print()
        return 0

    # Default: launch Qt 6 GUI
    try:
        from gworker_imager.gui.app import launch_gui
    except ModuleNotFoundError as exc:
        print(
            f"[ERR] PySide6 is required for the GUI ({exc}).\n"
            "      Install on Arch/gWorker with: sudo pacman -S pyside6\n"
            "      Or build the self-contained AppImage with: ./imager/build-appimage.sh",
            file=sys.stderr,
        )
        return 1

    return launch_gui(paths)


if __name__ == "__main__":
    raise SystemExit(main())
