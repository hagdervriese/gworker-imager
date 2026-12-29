"""Reader and comment-preserving updater for payload/apps.txt."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BuiltinAppSpec:
    key: str
    display_name: str
    line: str
    description: str


BUILTIN_APPS: list[BuiltinAppSpec] = [
    BuiltinAppSpec(
        key="@antigravity",
        display_name="Antigravity",
        line="@antigravity | Antigravity",
        description="Google Antigravity Hub (latest official Linux release)",
    ),
    BuiltinAppSpec(
        key="@android-studio",
        display_name="Android Studio",
        line="@android-studio | Android Studio",
        description="Official Android Studio Linux tarball (~1.6 GB)",
    ),
    BuiltinAppSpec(
        key="@lm-studio",
        display_name="LM Studio",
        line="@lm-studio | LM Studio",
        description="Official LM Studio AppImage for local LLMs (~1.0 GB)",
    ),
    BuiltinAppSpec(
        key="https://github.com/hagdervriese/gworker-janitor",
        display_name="gWorker Janitor",
        line="https://github.com/hagdervriese/gworker-janitor | gWorker Janitor | *x86_64.AppImage",
        description="Arch System Health Command Center & Quiet Watcher",
    ),
    BuiltinAppSpec(
        key="https://github.com/hagdervriese/looky",
        display_name="Looky",
        line="https://github.com/hagdervriese/looky | Looky | *linux-x86_64.tar.gz",
        description="Fast minimalist Image & PDF Viewer (set as default viewer)",
    ),
]


def load_apps_manifest(path: Path) -> tuple[dict[str, bool], list[str]]:
    """Return (builtin_enabled_map, custom_extra_lines) from payload/apps.txt."""
    enabled = {spec.key: False for spec in BUILTIN_APPS}
    custom_lines: list[str] = []

    if not path.is_file():
        return ({spec.key: True for spec in BUILTIN_APPS}, [])

    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        clean = raw.split("#", 1)[0].strip()
        if not clean:
            continue
        source = clean.split("|", 1)[0].strip()
        if source in enabled:
            enabled[source] = True
        else:
            custom_lines.append(clean)

    return enabled, custom_lines


def save_apps_manifest(path: Path, enabled: dict[str, bool], custom_lines: list[str]) -> None:
    """Write a clean, documented payload/apps.txt manifest."""
    lines = [
        "# ==============================================================================",
        "# gWorker Portable Applications Manifest (managed by appima in ~/Apps)",
        "# ==============================================================================",
        "# Format: SOURCE | DISPLAY_NAME | ASSET_GLOB_PATTERN",
        "# Managed by gWorker Imager (feel free to edit by hand too).",
        "# ==============================================================================",
        "",
    ]
    for spec in BUILTIN_APPS:
        lines.append(f"# {spec.description}")
        if enabled.get(spec.key, False):
            lines.append(spec.line)
        else:
            lines.append(f"# {spec.line}")
        lines.append("")

    cleaned_custom = [ln.strip() for ln in custom_lines if ln.strip() and not ln.strip().startswith("#")]
    if cleaned_custom:
        lines.append("# --- Custom Portable Apps ---")
        lines.extend(cleaned_custom)
        lines.append("")

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
