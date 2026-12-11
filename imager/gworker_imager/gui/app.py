"""QApplication launcher for gWorker Imager."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from gworker_imager import __version__
from gworker_imager.core.paths import ImagerPaths
from gworker_imager.gui.main_window import ImagerMainWindow

DESKTOP_ID = "gworker-imager"


def _find_icon_path(paths: ImagerPaths) -> Path | None:
    candidates: list[Path] = []
    appdir = os.environ.get("APPDIR")
    if appdir:
        candidates.append(Path(appdir) / "gworker-imager.svg")
    candidates.append(paths.repo_root / "imager" / "gworker-imager.svg")
    candidates.append(Path(__file__).resolve().parents[2] / "gworker-imager.svg")
    for p in candidates:
        if p.is_file():
            return p
    return None


def _ensure_wayland_desktop_icon(paths: ImagerPaths, icon_path: Path) -> None:
    """Install user-local icon + .desktop entry so Wayland/Plasma 6 shows the app icon."""
    try:
        icon_dir = Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps"
        app_dir = Path.home() / ".local" / "share" / "applications"
        icon_dir.mkdir(parents=True, exist_ok=True)
        app_dir.mkdir(parents=True, exist_ok=True)

        installed_icon = icon_dir / f"{DESKTOP_ID}.svg"
        src_bytes = icon_path.read_bytes()
        changed = False
        if not installed_icon.is_file() or installed_icon.read_bytes() != src_bytes:
            installed_icon.write_bytes(src_bytes)
            changed = True

        desktop_file = app_dir / f"{DESKTOP_ID}.desktop"
        # Do not overwrite an AppImage launcher managed externally (e.g. via appima)
        if desktop_file.is_file():
            existing = desktop_file.read_text(encoding="utf-8", errors="ignore")
            if ".AppImage" in existing and not os.environ.get("APPIMAGE"):
                return

        exec_cmd = os.environ.get("APPIMAGE") or str(paths.repo_root / "run-imager.sh")
        desktop_content = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=gWorker Imager\n"
            "GenericName=Setup & Test Installation Media\n"
            "Comment=Setup & Test gWorker Installation Media\n"
            f"Exec={exec_cmd}\n"
            f"Icon={installed_icon}\n"
            "Categories=System;\n"
            "Terminal=false\n"
            f"StartupWMClass={DESKTOP_ID}\n"
        )
        if not desktop_file.is_file() or desktop_file.read_text(encoding="utf-8", errors="ignore") != desktop_content:
            desktop_file.write_text(desktop_content, encoding="utf-8")
            changed = True

        if changed:
            for cmd in (
                ["update-desktop-database", str(app_dir)],
                ["kbuildsycoca6"],
            ):
                if shutil.which(cmd[0]):
                    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except OSError:
        pass


def launch_gui(paths: ImagerPaths) -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("gWorker Imager")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("gWorker")
    app.setDesktopFileName(DESKTOP_ID)

    icon_path = _find_icon_path(paths)
    if icon_path:
        _ensure_wayland_desktop_icon(paths, icon_path)
        icon = QIcon(str(icon_path))
        app.setWindowIcon(icon)
    else:
        icon = QIcon()

    window = ImagerMainWindow(paths)
    if not icon.isNull():
        window.setWindowIcon(icon)
    window.show()
    return app.exec()
