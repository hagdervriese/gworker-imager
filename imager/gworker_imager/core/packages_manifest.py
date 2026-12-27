"""Reader and section-preserving updater for extra Arch packages in payload/packages.txt."""

from __future__ import annotations

import re
from pathlib import Path

EXTRA_SECTION_HEADER = "# --- Extra Arch Packages (Added via gWorker Imager) ---"
_PKG_NAME_RE = re.compile(r"^[a-z0-9@._+-]+$")


def sanitize_package_name(name: str) -> str:
    """Return a clean lowercase Arch package name, or empty string if invalid."""
    pkg = name.strip().lower()
    if not pkg or pkg.startswith("#") or not _PKG_NAME_RE.match(pkg):
        return ""
    return pkg


def load_extra_packages(path: Path) -> list[str]:
    """Read user-added official Arch packages from the Imager section of payload/packages.txt."""
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    in_section = False
    extras: list[str] = []
    seen: set[str] = set()
    for raw in lines:
        stripped = raw.strip()
        if stripped == EXTRA_SECTION_HEADER:
            in_section = True
            continue
        if not in_section:
            continue
        if stripped.startswith("# ---"):
            break
        clean = raw.split("#", 1)[0].strip()
        if not clean:
            continue
        pkg = sanitize_package_name(clean)
        if pkg and pkg not in seen:
            seen.add(pkg)
            extras.append(pkg)
    return extras


def load_base_packages(path: Path) -> set[str]:
    """Return the set of base official Arch package names defined above the Imager extra section."""
    if not path.is_file():
        return set()
    pkgs: set[str] = set()
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if raw.strip() == EXTRA_SECTION_HEADER:
            break
        clean = raw.split("#", 1)[0].strip()
        if clean:
            pkg = sanitize_package_name(clean)
            if pkg:
                pkgs.add(pkg)
    return pkgs


def save_extra_packages(path: Path, extra_packages: list[str]) -> None:
    """Update ONLY the Extra Arch Packages section of payload/packages.txt, preserving all base packages."""
    base_lines: list[str] = []
    if path.is_file():
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if raw.strip() == EXTRA_SECTION_HEADER:
                break
            base_lines.append(raw)

    while base_lines and not base_lines[-1].strip():
        base_lines.pop()

    base_pkgs = {
        sanitize_package_name(ln.split("#", 1)[0])
        for ln in base_lines
        if ln.split("#", 1)[0].strip()
    }
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in extra_packages:
        pkg = sanitize_package_name(raw)
        if pkg and pkg not in seen and pkg not in base_pkgs:
            seen.add(pkg)
            cleaned.append(pkg)

    out_lines = list(base_lines)
    if cleaned:
        if out_lines:
            out_lines.append("")
        out_lines.append(EXTRA_SECTION_HEADER)
        out_lines.extend(cleaned)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
