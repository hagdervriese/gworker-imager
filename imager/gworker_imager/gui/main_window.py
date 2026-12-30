"""Calm 5-step Raspberry Pi Imager-style Qt 6 Wizard for gWorker."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QCompleter,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from gworker_imager import __version__
from gworker_imager.core.apps_manifest import BUILTIN_APPS, load_apps_manifest, save_apps_manifest
from gworker_imager.core.config import (
    GWorkerConfig,
    discover_keymaps,
    discover_ssh_pubkeys,
    discover_timezones,
    hash_password_sha512,
    load_config,
    parse_keymap_value,
    save_config,
    validate_config,
)
from gworker_imager.core.iso import (
    IsoStatus,
    check_official_iso_status,
    ensure_official_arch_iso,
    resolve_upstream_app_urls,
)
from gworker_imager.core.packages_manifest import (
    load_base_packages,
    load_extra_packages,
    sanitize_package_name,
    save_extra_packages,
)
from gworker_imager.core.paths import ImagerPaths
from gworker_imager.core.runner import (
    build_make_usb_cmd,
    build_vm_cmd,
    check_vm_capabilities,
    inspect_vm_image_cache,
    run_streaming_command,
)
from gworker_imager.core.usb import (
    UsbDevice,
    find_mounted_gworker_conf,
    list_usb_devices,
    write_presets_to_mounted_stick,
)
from gworker_imager.gui.add_app_dialog import AddAppWizardDialog


class _WorkerThread(QThread):
    log_line = Signal(str)
    progress = Signal(int, int, str)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, fn: Callable[[Callable[[str], None], Callable[[int, int, str], None], threading.Event], str]) -> None:
        super().__init__()
        self._fn = fn
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            msg = self._fn(self.log_line.emit, self.progress.emit, self.cancel_event)
            self.finished_ok.emit(msg)
        except Exception as exc:
            self.failed.emit(str(exc))


class _IsoCheckThread(QThread):
    progress = Signal(int, int, str)
    checked = Signal(int, object)

    def __init__(self, gen: int, iso_path: Path) -> None:
        super().__init__()
        self._gen = gen
        self._iso_path = iso_path
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            status = check_official_iso_status(
                self._iso_path,
                progress_cb=self.progress.emit,
                cancel_event=self.cancel_event,
            )
            if not self.cancel_event.is_set():
                self.checked.emit(self._gen, status)
        except InterruptedError:
            pass
        except Exception as exc:
            if not self.cancel_event.is_set():
                size = self._iso_path.stat().st_size if self._iso_path.is_file() else 0
                self.checked.emit(
                    self._gen,
                    IsoStatus(
                        local_path=self._iso_path,
                        exists=self._iso_path.is_file(),
                        size_bytes=size,
                        expected_sha256="",
                        is_latest_verified=False,
                        error=str(exc),
                    ),
                )


class ImagerMainWindow(QMainWindow):
    def __init__(self, paths: ImagerPaths) -> None:
        super().__init__()
        self.paths = paths
        self.cfg: GWorkerConfig = load_config(paths.gworker_conf)
        self.apps_enabled, self.custom_apps = load_apps_manifest(paths.apps_txt)
        self.extra_packages: list[str] = load_extra_packages(paths.packages_txt)
        self.usb_devices: list[UsbDevice] = []
        self._worker: _WorkerThread | None = None
        self._busy: bool = False
        self._active_task_target: str = ""  # "iso" | "vm" | "usb" | ""
        self._seed_vm_cache_initialized: bool = False
        self._iso_status: IsoStatus | None = None
        self._iso_checking: bool = False
        self._iso_check_gen: int = 0
        self._iso_check_thread: _IsoCheckThread | None = None
        self._last_checked_iso_path: Path | None = None

        self.setWindowTitle(f"gWorker Imager v{__version__}")
        self.resize(960, 720)
        self.setMinimumSize(820, 600)

        root = QWidget()
        self.setCentralWidget(root)
        main_layout = QVBoxLayout(root)
        main_layout.setContentsMargins(16, 14, 16, 14)
        main_layout.setSpacing(12)

        # --- Top Step Navigation Strip ---------------------------------------
        header = QHBoxLayout()
        title = QLabel("<b>gWorker Imager</b> - Setup & Test Installation Media")
        title.setStyleSheet("font-size: 15px;")
        header.addWidget(title)
        header.addStretch()
        main_layout.addLayout(header)

        step_bar = QHBoxLayout()
        self._step_buttons: list[QPushButton] = []
        step_titles = [
            "1. Boot Stick OS",
            "2. Presets New OS",
            "3. Additional Apps",
            "4. VM Testing",
            "5. Setup Media",
        ]
        for idx, label in enumerate(step_titles):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.clicked.connect(lambda _checked, i=idx: self._go_step(i))
            self._step_buttons.append(btn)
            step_bar.addWidget(btn)
        main_layout.addLayout(step_bar)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        main_layout.addWidget(sep)

        # --- Wizard Pages -----------------------------------------------------
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_page_boot_os())
        self.stack.addWidget(self._build_page_system())
        self.stack.addWidget(self._build_page_stack())
        self.stack.addWidget(self._build_page_vm_testing())
        self.stack.addWidget(self._build_page_setup_media())
        main_layout.addWidget(self.stack, 1)

        # --- Bottom Navigation Bar --------------------------------------------
        nav = QHBoxLayout()
        self.btn_back = QPushButton("← Back")
        self.btn_back.clicked.connect(self._prev_step)
        self.btn_next = QPushButton("Next →")
        self.btn_next.clicked.connect(self._next_step)
        nav.addWidget(self.btn_back)
        nav.addStretch()
        nav.addWidget(self.btn_next)
        main_layout.addLayout(nav)

        self._populate_fields_from_config()
        self._refresh_usb_devices()
        self._update_iso_ui()
        self._go_step(0)
        QTimer.singleShot(50, self._start_iso_verification)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._autosave_draft()
        if self._iso_check_thread and self._iso_check_thread.isRunning():
            self._iso_check_thread.cancel_event.set()
            self._iso_check_thread.wait(1500)
        super().closeEvent(event)

    # ==========================================================================
    # Page 1: Boot Stick OS (Official Arch ISO & Optional Config Import)
    # ==========================================================================
    def _build_page_boot_os(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(12)

        # Official Arch ISO Source
        iso_box = QGroupBox("Arch Linux Boot ISO (Zero Docker — Direct Official Mirror)")
        iso_lay = QVBoxLayout(iso_box)
        self.lbl_iso_status = QLabel()
        self.lbl_iso_status.setWordWrap(True)
        iso_lay.addWidget(self.lbl_iso_status)

        iso_row = QHBoxLayout()
        self.edit_iso_path = QLineEdit(str(self.paths.official_iso_path))
        self.edit_iso_path.editingFinished.connect(self._on_iso_path_changed)
        self.btn_browse_iso = QPushButton("Browse…")
        self.btn_browse_iso.clicked.connect(self._browse_iso)
        self.btn_fetch_iso = QPushButton("Download / Verify Latest Official Arch ISO")
        self.btn_fetch_iso.clicked.connect(self._fetch_official_iso)
        iso_row.addWidget(self.edit_iso_path, 1)
        iso_row.addWidget(self.btn_browse_iso)
        iso_row.addWidget(self.btn_fetch_iso)
        iso_lay.addLayout(iso_row)

        self.iso_progress = QProgressBar()
        self.iso_progress.setVisible(False)
        iso_lay.addWidget(self.iso_progress)
        layout.addWidget(iso_box)

        # Optional Config Import from Existing gWorker Stick
        import_box = QGroupBox("Existing gWorker Stick Configuration (Optional)")
        import_lay = QVBoxLayout(import_box)
        import_hint = QLabel(
            "gWorker media uses 3 partitions: <b>GWORK_BOOT</b> (official Arch ISO), "
            "<b>GWORKER</b> (editable config & scripts), and <b>GWORK_CACHE</b> (persistent download cache).<br>"
            "Already have a gWorker USB stick? Load its <code>gworker.conf</code> now before customizing Steps 2 & 3."
        )
        import_hint.setWordWrap(True)
        import_hint.setTextFormat(Qt.TextFormat.RichText)
        import_lay.addWidget(import_hint)

        import_row = QHBoxLayout()
        self.btn_load_from_usb_p1 = QPushButton("Load Config from Stick…")
        self.btn_load_from_usb_p1.clicked.connect(self._load_config_from_usb)
        import_row.addWidget(self.btn_load_from_usb_p1)
        import_row.addStretch()
        import_lay.addLayout(import_row)
        layout.addWidget(import_box)

        layout.addStretch()
        return page

    # ==========================================================================
    # Page 2: System, Credentials, Disk, Network & Remote
    # ==========================================================================
    def _build_page_system(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setSpacing(10)

        # Identity & Localization
        id_box = QGroupBox("Identity & Localization")
        id_form = QFormLayout(id_box)
        self.edit_hostname = QLineEdit()
        self.edit_username = QLineEdit()

        pw_row = QHBoxLayout()
        self.edit_password = QLineEdit()
        self.edit_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.chk_show_pw = QCheckBox("Show")
        self.chk_show_pw.toggled.connect(
            lambda on: self.edit_password.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
            )
        )
        self.btn_hash_pw = QPushButton("Hash SHA-512")
        self.btn_hash_pw.setToolTip("Convert plaintext password to a $6$ SHA-512 hash on the USB")
        self.btn_hash_pw.clicked.connect(self._hash_user_password)
        pw_row.addWidget(self.edit_password, 1)
        pw_row.addWidget(self.chk_show_pw)
        pw_row.addWidget(self.btn_hash_pw)

        ssh_row = QHBoxLayout()
        self.edit_ssh_key = QLineEdit()
        self.edit_ssh_key.setPlaceholderText("Optional ssh-ed25519 AAAA... for passwordless SSH")
        self.btn_import_ssh = QPushButton("Import ~/.ssh Key")
        self.btn_import_ssh.clicked.connect(self._import_ssh_key)
        ssh_row.addWidget(self.edit_ssh_key, 1)
        ssh_row.addWidget(self.btn_import_ssh)

        self.combo_timezone = QComboBox()
        self.combo_timezone.setEditable(True)
        self.combo_timezone.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.combo_timezone.addItems(discover_timezones())
        tz_completer = QCompleter(self.combo_timezone.model(), self.combo_timezone)
        tz_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        tz_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.combo_timezone.setCompleter(tz_completer)
        self.combo_timezone.setToolTip("Type to filter (e.g. 'Berlin', 'New_York') or pick from the list")

        self.edit_locale = QLineEdit()
        self.edit_extra_locales = QLineEdit()

        self.combo_keymap = QComboBox()
        self.combo_keymap.setEditable(True)
        self.combo_keymap.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        for km_id, km_label in discover_keymaps():
            self.combo_keymap.addItem(km_label, km_id)
        km_completer = QCompleter(self.combo_keymap.model(), self.combo_keymap)
        km_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        km_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.combo_keymap.setCompleter(km_completer)
        self.combo_keymap.setToolTip("Type a language or keymap (e.g. 'German', 'de-latin1', 'us') or pick from the list")

        id_form.addRow("Hostname:", self.edit_hostname)
        id_form.addRow("Username:", self.edit_username)
        id_form.addRow("Login Password:", pw_row)
        id_form.addRow("SSH Public Key:", ssh_row)
        id_form.addRow("Timezone:", self.combo_timezone)
        id_form.addRow("Primary Locale:", self.edit_locale)
        id_form.addRow("Extra Locales:", self.edit_extra_locales)
        id_form.addRow("Keyboard Layout:", self.combo_keymap)
        layout.addWidget(id_box)

        # Disk & Persistence
        disk_box = QGroupBox("Target Disk & Partition Layout (/boot + / Btrfs Snapper + /home)")
        disk_form = QFormLayout(disk_box)
        self.edit_target_disk = QLineEdit()
        self.spin_root_gb = QSpinBox()
        self.spin_root_gb.setRange(20, 2000)
        self.spin_root_gb.setSuffix(" GiB")
        self.combo_home_fs = QComboBox()
        self.combo_home_fs.addItems(["ext4", "btrfs"])
        self.chk_preserve_home = QCheckBox(
            "PRESERVE_HOME (OS reinstall only — wipes /boot & / while keeping existing /home intact)"
        )
        disk_form.addRow("Target Disk:", self.edit_target_disk)
        disk_form.addRow("System '/' Size:", self.spin_root_gb)
        disk_form.addRow("'/home' Filesystem:", self.combo_home_fs)
        disk_form.addRow("", self.chk_preserve_home)
        layout.addWidget(disk_box)

        # Network, Remote RDP & LAN Share
        net_box = QGroupBox("Network, Headless Remmina RDP & ~/xchange LAN Share")
        net_form = QFormLayout(net_box)
        self.edit_wifi_ssid = QLineEdit()
        self.edit_wifi_ssid.setPlaceholderText("Leave empty for Ethernet")
        self.edit_wifi_pass = QLineEdit()
        self.edit_wifi_pass.setEchoMode(QLineEdit.EchoMode.Password)

        rdp_row = QHBoxLayout()
        self.chk_headless_rdp = QCheckBox("Enable Headless KRDP")
        self.chk_autolock = QCheckBox("Auto-Lock Console")
        rdp_row.addWidget(self.chk_headless_rdp)
        rdp_row.addWidget(self.chk_autolock)
        rdp_row.addWidget(QLabel("Port:"))
        self.spin_rdp_port = QSpinBox()
        self.spin_rdp_port.setRange(1, 65535)
        rdp_row.addWidget(self.spin_rdp_port)
        rdp_row.addStretch()

        self.combo_suspend = QComboBox()
        self.combo_suspend.addItems(["auto", "true", "false"])
        self.combo_suspend.setToolTip("auto = disable idle standby on desktops, keep on laptops")

        xchange_row = QHBoxLayout()
        self.chk_xchange = QCheckBox("Share ~/xchange on LAN (SMB3 + Avahi + WSDD)")
        self.combo_xchange_mode = QComboBox()
        self.combo_xchange_mode.addItems(["auth", "guest"])
        xchange_row.addWidget(self.chk_xchange)
        xchange_row.addWidget(QLabel("Mode:"))
        xchange_row.addWidget(self.combo_xchange_mode)
        xchange_row.addStretch()

        net_form.addRow("Wi-Fi SSID:", self.edit_wifi_ssid)
        net_form.addRow("Wi-Fi Password:", self.edit_wifi_pass)
        net_form.addRow("Remote Desktop:", rdp_row)
        net_form.addRow("Disable Auto-Suspend:", self.combo_suspend)
        net_form.addRow("LAN Exchange:", xchange_row)
        layout.addWidget(net_box)

        scroll.setWidget(inner)
        return scroll

    # ==========================================================================
    # Page 3: Workstation Stack, Portable Apps & Cache Prep
    # ==========================================================================
    def _build_page_stack(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setSpacing(10)

        # Desktop & Official Stack
        stack_box = QGroupBox("Desktop & Official Arch Workstation Stack")
        grid = QGridLayout(stack_box)
        self.combo_kde_theme = QComboBox()
        self.combo_kde_theme.addItems(["breeze-dark", "breeze-light"])
        self.combo_kde_layout = QComboBox()
        self.combo_kde_layout.addItems(["gworker", "default"])
        self.combo_gpu = QComboBox()
        self.combo_gpu.addItems(["auto", "amd", "nvidia", "intel", "none"])

        grid.addWidget(QLabel("KDE Theme:"), 0, 0)
        grid.addWidget(self.combo_kde_theme, 0, 1)
        grid.addWidget(QLabel("KDE Layout:"), 0, 2)
        grid.addWidget(self.combo_kde_layout, 0, 3)
        grid.addWidget(QLabel("GPU Profile:"), 1, 0)
        grid.addWidget(self.combo_gpu, 1, 1)

        self.chk_chrome = QCheckBox("Google Chrome (direct)")
        self.chk_gemini_app = QCheckBox("Gemini Desktop App")
        self.chk_portainer_app = QCheckBox("Portainer Desktop App")
        self.chk_docker = QCheckBox("Docker + Compose")
        self.chk_portainer = QCheckBox("Portainer CE Container")
        self.chk_android_deps = QCheckBox("Android/KVM Host Deps")
        self.chk_agy_cli = QCheckBox("Antigravity CLI (agy)")
        self.chk_appima = QCheckBox("appima Manager (~/Apps)")
        self.chk_ollama = QCheckBox("Background Ollama Daemon")
        self.chk_usb_cache = QCheckBox("Use Smart USB Cache (GWORK_CACHE)")
        self.chk_blender = QCheckBox("Blender 3D Suite (official Arch)")
        self.chk_blender_mcp = QCheckBox("Blender MCP Server (Antigravity)")
        self.chk_blender.toggled.connect(self.chk_blender_mcp.setEnabled)
        self.chk_docker.toggled.connect(self._sync_docker_portainer_controls)
        self.chk_portainer.toggled.connect(self._sync_docker_portainer_controls)

        checks = [
            self.chk_chrome, self.chk_gemini_app, self.chk_portainer_app,
            self.chk_docker, self.chk_portainer, self.chk_android_deps,
            self.chk_agy_cli, self.chk_appima, self.chk_ollama, self.chk_usb_cache,
            self.chk_blender, self.chk_blender_mcp,
        ]
        for idx, chk in enumerate(checks):
            grid.addWidget(chk, 2 + idx // 2, (idx % 2) * 2, 1, 2)
        layout.addWidget(stack_box)

        # Portainer Pre-Init Credentials
        self.port_box = QGroupBox("Portainer CE Auto-Initialization (Optional — Avoids 5-Min Timeout)")
        port_form = QFormLayout(self.port_box)
        self.edit_portainer_user = QLineEdit()
        self.edit_portainer_user.setPlaceholderText("Defaults to USERNAME if blank")
        self.edit_portainer_pass = QLineEdit()
        self.edit_portainer_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit_portainer_pass.setPlaceholderText("Minimum 12 characters (leave blank to set up manually)")
        self.lbl_portainer_len = QLabel("")
        self.edit_portainer_pass.textChanged.connect(self._update_portainer_hint)
        port_form.addRow("Portainer Admin User:", self.edit_portainer_user)
        port_form.addRow("Portainer Password:", self.edit_portainer_pass)
        port_form.addRow("", self.lbl_portainer_len)
        layout.addWidget(self.port_box)

        # Portable Apps (apps.txt) & Guided App Discovery Wizard
        apps_box = QGroupBox("Additional Apps (~/Apps via appima & Extra Official Arch Packages)")
        apps_lay = QVBoxLayout(apps_box)

        wizard_row = QHBoxLayout()
        wizard_hint = QLabel(
            "Want to add your own apps (e.g. Thunderbird, Obsidian, LibreOffice, KeePassXC)?"
        )
        wizard_hint.setWordWrap(True)
        self.btn_add_app_wizard = QPushButton("+ Add App Wizard…")
        self.btn_add_app_wizard.setStyleSheet("font-weight: bold; padding: 5px 12px;")
        self.btn_add_app_wizard.clicked.connect(self._open_add_app_wizard)
        wizard_row.addWidget(wizard_hint, 1)
        wizard_row.addWidget(self.btn_add_app_wizard)
        apps_lay.addLayout(wizard_row)

        self._app_checks: dict[str, QCheckBox] = {}
        for spec in BUILTIN_APPS:
            chk = QCheckBox(f"{spec.display_name} — {spec.description}")
            self._app_checks[spec.key] = chk
            apps_lay.addWidget(chk)

        apps_lay.addWidget(QLabel("Extra custom portable apps (payload/apps.txt — one per line: SOURCE | Name | Pattern):"))
        self.edit_custom_apps = QPlainTextEdit()
        self.edit_custom_apps.setMaximumHeight(75)
        apps_lay.addWidget(self.edit_custom_apps)

        apps_lay.addWidget(QLabel("Extra official Arch packages (payload/packages.txt — one package name per line, core/extra only):"))
        self.edit_extra_packages = QPlainTextEdit()
        self.edit_extra_packages.setMaximumHeight(65)
        self.edit_extra_packages.setPlaceholderText("e.g. thunderbird, libreoffice-fresh, keepassxc (or use + Add App Wizard…)")
        apps_lay.addWidget(self.edit_extra_packages)

        sched_row = QHBoxLayout()
        sched_row.addWidget(QLabel("gworker-update schedule:"))
        self.combo_update_sched = QComboBox()
        self.combo_update_sched.addItems(["weekly", "daily", "off"])
        sched_row.addWidget(self.combo_update_sched)
        sched_row.addWidget(QLabel("Janitor watcher:"))
        self.combo_janitor_sched = QComboBox()
        self.combo_janitor_sched.addItems(["weekly", "daily", "off"])
        sched_row.addWidget(self.combo_janitor_sched)
        sched_row.addStretch()
        apps_lay.addLayout(sched_row)

        btn_check_upstream = QPushButton("Check Live Upstream App Versions")
        btn_check_upstream.clicked.connect(self._check_upstream_versions)
        apps_lay.addWidget(btn_check_upstream)
        self.lbl_upstream_preview = QLabel("")
        self.lbl_upstream_preview.setWordWrap(True)
        apps_lay.addWidget(self.lbl_upstream_preview)
        layout.addWidget(apps_box)

        scroll.setWidget(inner)
        return scroll

    # ==========================================================================
    # Page 4: VM Testing (Build Sparse VM Image & Launch Local QEMU/KVM Preview)
    # ==========================================================================
    def _build_page_vm_testing(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(10)

        self.lbl_vm_summary = QLabel()
        self.lbl_vm_summary.setWordWrap(True)
        self.lbl_vm_summary.setTextFormat(Qt.TextFormat.RichText)
        summary_box = QGroupBox("Configuration Summary")
        s_lay = QVBoxLayout(summary_box)
        s_lay.addWidget(self.lbl_vm_summary)
        layout.addWidget(summary_box)

        # Local VM Preview Controls
        vm_box = QGroupBox("Local QEMU/KVM UEFI Virtual Machine Testing")
        vm_lay = QVBoxLayout(vm_box)
        self.lbl_vm_status = QLabel()
        self.lbl_vm_status.setWordWrap(True)
        self.lbl_vm_status.setTextFormat(Qt.TextFormat.RichText)
        vm_lay.addWidget(self.lbl_vm_status)

        img_row = QHBoxLayout()
        img_row.addWidget(QLabel("VM Image Size (MiB, sparse):"))
        self.spin_img_mb = QSpinBox()
        self.spin_img_mb.setRange(2560, 65536)
        self.spin_img_mb.setSingleStep(1024)
        self.spin_img_mb.setValue(10240)
        self.spin_img_mb.valueChanged.connect(lambda _v: self._refresh_vm_page())
        img_row.addWidget(self.spin_img_mb)
        img_row.addStretch()
        self.btn_vm_save_only = QPushButton("Save Config Files")
        self.btn_vm_save_only.clicked.connect(self._save_all_configs)
        img_row.addWidget(self.btn_vm_save_only)
        vm_lay.addLayout(img_row)

        vm_btns = QHBoxLayout()
        self.btn_build_vm_image = QPushButton("1. Build / Update VM Image")
        self.btn_build_vm_image.setStyleSheet("font-weight: bold; padding: 6px 14px;")
        self.btn_build_vm_image.clicked.connect(self._run_build_vm_image)
        self.btn_vm_install = QPushButton("2. Start Fresh VM Install")
        self.btn_vm_install.clicked.connect(lambda: self._launch_vm("reset-and-install"))
        self.btn_vm_boot = QPushButton("3. Boot Installed VM Disk")
        self.btn_vm_boot.clicked.connect(lambda: self._launch_vm("boot-disk"))
        self.btn_vm_cancel = QPushButton("Cancel")
        self.btn_vm_cancel.setEnabled(False)
        self.btn_vm_cancel.clicked.connect(self._cancel_running_task)
        vm_btns.addWidget(self.btn_build_vm_image)
        vm_btns.addWidget(self.btn_vm_install)
        vm_btns.addWidget(self.btn_vm_boot)
        vm_btns.addStretch()
        vm_btns.addWidget(self.btn_vm_cancel)
        vm_lay.addLayout(vm_btns)
        layout.addWidget(vm_box)

        self.vm_progress = QProgressBar()
        self.vm_progress.setRange(0, 0)
        self.vm_progress.setVisible(False)
        layout.addWidget(self.vm_progress)

        self.vm_log_view = QPlainTextEdit()
        self.vm_log_view.setReadOnly(True)
        self.vm_log_view.setPlaceholderText("Live VM image build and QEMU launch output will appear here…")
        layout.addWidget(self.vm_log_view, 1)

        return page

    # ==========================================================================
    # Page 5: Setup Media (Select USB Stick, Write Mode & Flash)
    # ==========================================================================
    def _build_page_setup_media(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(10)

        # Removable USB Selection & Mode
        usb_box = QGroupBox("Removable USB Target (Internal OS Disks Automatically Hidden)")
        usb_lay = QVBoxLayout(usb_box)
        row = QHBoxLayout()
        self.combo_usb = QComboBox()
        self.combo_usb.currentIndexChanged.connect(lambda _idx: self._refresh_setup_media_page())
        self.btn_refresh_usb = QPushButton("Refresh")
        self.btn_refresh_usb.clicked.connect(self._refresh_usb_devices)
        self.btn_load_from_usb_p5 = QPushButton("Load Config from Stick…")
        self.btn_load_from_usb_p5.clicked.connect(self._load_config_from_usb)
        row.addWidget(self.combo_usb, 1)
        row.addWidget(self.btn_refresh_usb)
        row.addWidget(self.btn_load_from_usb_p5)
        usb_lay.addLayout(row)

        self.mode_group = QButtonGroup(self)
        self.rb_usb_full = QRadioButton(
            "Create / Upgrade USB Stick (3-partition: GWORK_BOOT + GWORKER + persistent GWORK_CACHE)"
        )
        self.rb_usb_payload = QRadioButton(
            "Quick-Update Existing USB Scripts & Presets (2s — updates Partition 2 GWORKER; keeps Boot & Cache)"
        )
        self.rb_usb_full.setChecked(True)
        for rb in (self.rb_usb_full, self.rb_usb_payload):
            self.mode_group.addButton(rb)
            usb_lay.addWidget(rb)
            rb.toggled.connect(self._update_usb_mode_controls)

        self.chk_clear_cache = QCheckBox(
            "Explicitly clear GWORK_CACHE partition (off by default — preserves cached downloads)"
        )
        self.chk_clear_cache.setChecked(False)
        usb_lay.addWidget(self.chk_clear_cache)

        self.chk_seed_from_vm = QCheckBox(
            "Pre-fill USB GWORK_CACHE from VM test image (faster real-hardware install)"
        )
        self.chk_seed_from_vm.setChecked(False)
        self.chk_seed_from_vm.setEnabled(False)
        usb_lay.addWidget(self.chk_seed_from_vm)
        layout.addWidget(usb_box)

        # Review Summary
        self.lbl_usb_summary = QLabel()
        self.lbl_usb_summary.setWordWrap(True)
        self.lbl_usb_summary.setTextFormat(Qt.TextFormat.RichText)
        summary_box = QGroupBox("Review Summary")
        s_lay = QVBoxLayout(summary_box)
        s_lay.addWidget(self.lbl_usb_summary)
        layout.addWidget(summary_box)

        # Primary USB Write Actions
        act_row = QHBoxLayout()
        self.btn_usb_save_only = QPushButton("Save Config Files")
        self.btn_usb_save_only.clicked.connect(self._save_all_configs)

        self.btn_update_presets_usb = QPushButton("Update Presets on Stick")
        self.btn_update_presets_usb.setToolTip(
            "Rewrite only gworker.conf (Wi-Fi, credentials, presets), apps.txt & packages.txt on an existing gWorker stick"
        )
        self.btn_update_presets_usb.setEnabled(False)
        self.btn_update_presets_usb.clicked.connect(self._run_update_presets_usb)

        self.btn_write_usb = QPushButton("Write / Update USB Stick")
        self.btn_write_usb.setStyleSheet("font-weight: bold; padding: 6px 14px;")
        self.btn_write_usb.clicked.connect(self._run_write_usb)

        self.btn_usb_cancel = QPushButton("Cancel")
        self.btn_usb_cancel.setEnabled(False)
        self.btn_usb_cancel.clicked.connect(self._cancel_running_task)

        act_row.addWidget(self.btn_usb_save_only)
        act_row.addWidget(self.btn_update_presets_usb)
        act_row.addWidget(self.btn_write_usb)
        act_row.addStretch()
        act_row.addWidget(self.btn_usb_cancel)
        layout.addLayout(act_row)

        # Live Log Output
        self.usb_progress = QProgressBar()
        self.usb_progress.setRange(0, 0)
        self.usb_progress.setVisible(False)
        layout.addWidget(self.usb_progress)

        self.usb_log_view = QPlainTextEdit()
        self.usb_log_view.setReadOnly(True)
        self.usb_log_view.setPlaceholderText("Live USB creation output will appear here…")
        layout.addWidget(self.usb_log_view, 1)

        return page

    # ==========================================================================
    # Navigation & Data Sync
    # ==========================================================================
    def _go_step(self, idx: int) -> None:
        prev_idx = self.stack.currentIndex()
        if prev_idx in (1, 2) and prev_idx != idx:
            self._autosave_draft()
        self.stack.setCurrentIndex(idx)
        for i, btn in enumerate(self._step_buttons):
            btn.setChecked(i == idx)
        self.btn_back.setEnabled(idx > 0)
        self.btn_next.setEnabled(idx < self.stack.count() - 1)
        if idx == 3:
            self._refresh_vm_page()
        elif idx == 4:
            self._refresh_setup_media_page()

    def _prev_step(self) -> None:
        self._go_step(max(0, self.stack.currentIndex() - 1))

    def _next_step(self) -> None:
        self._go_step(min(self.stack.count() - 1, self.stack.currentIndex() + 1))

    def _update_usb_mode_controls(self) -> None:
        is_payload_only = self.rb_usb_payload.isChecked()
        self.chk_clear_cache.setEnabled(not is_payload_only)
        self._refresh_setup_media_page()

    def _populate_fields_from_config(self) -> None:
        c = self.cfg
        self.edit_hostname.setText(c.HOSTNAME)
        self.edit_username.setText(c.USERNAME)
        self.edit_password.setText(c.PASSWORD)
        self.edit_ssh_key.setText(c.SSH_AUTHORIZED_KEY)
        tz_idx = self.combo_timezone.findText(c.TIMEZONE, Qt.MatchFlag.MatchFixedString)
        if tz_idx >= 0:
            self.combo_timezone.setCurrentIndex(tz_idx)
        else:
            self.combo_timezone.setCurrentText(c.TIMEZONE)
        self.edit_locale.setText(c.LOCALE)
        self.edit_extra_locales.setText(c.EXTRA_LOCALES)
        km_idx = self.combo_keymap.findData(c.KEYMAP)
        if km_idx >= 0:
            self.combo_keymap.setCurrentIndex(km_idx)
        else:
            self.combo_keymap.setCurrentText(c.KEYMAP)

        self.edit_target_disk.setText(c.TARGET_DISK)
        self.spin_root_gb.setValue(int(c.ROOT_SIZE_GB) if c.ROOT_SIZE_GB.isdigit() else 100)
        self.combo_home_fs.setCurrentText(c.HOME_FS)
        self.chk_preserve_home.setChecked(c.PRESERVE_HOME == "true")

        self.edit_wifi_ssid.setText(c.WIFI_SSID)
        self.edit_wifi_pass.setText(c.WIFI_PASSWORD)
        self.chk_headless_rdp.setChecked(c.ENABLE_HEADLESS_RDP == "true")
        self.chk_autolock.setChecked(c.HEADLESS_AUTOLOCK == "true")
        self.spin_rdp_port.setValue(int(c.RDP_PORT) if c.RDP_PORT.isdigit() else 3389)
        self.combo_suspend.setCurrentText(c.DISABLE_AUTO_SUSPEND)
        self.chk_xchange.setChecked(c.ENABLE_XCHANGE_SHARE == "true")
        self.combo_xchange_mode.setCurrentText(c.XCHANGE_SHARE_MODE)

        self.combo_kde_theme.setCurrentText(c.KDE_THEME)
        self.combo_kde_layout.setCurrentText(c.KDE_LAYOUT)
        self.combo_gpu.setCurrentText(c.GPU_VENDOR)
        self.chk_chrome.setChecked(c.INSTALL_GOOGLE_CHROME == "true")
        self.chk_gemini_app.setChecked(c.INSTALL_GEMINI_APP == "true")
        self.chk_portainer_app.setChecked(c.INSTALL_PORTAINER_APP == "true")
        self.chk_docker.setChecked(c.INSTALL_DOCKER == "true")
        self.chk_portainer.setChecked(c.INSTALL_PORTAINER == "true")
        self.chk_android_deps.setChecked(c.INSTALL_ANDROID_DEPS == "true")
        self.chk_agy_cli.setChecked(c.INSTALL_ANTIGRAVITY_CLI == "true")
        self.chk_appima.setChecked(c.INSTALL_APPIMA == "true")
        self.chk_ollama.setChecked(c.INSTALL_LOCAL_LLM == "true")
        self.chk_usb_cache.setChecked(c.USE_USB_CACHE == "true")
        self.chk_blender.setChecked(c.INSTALL_BLENDER == "true")
        self.chk_blender_mcp.setChecked(c.INSTALL_BLENDER_MCP == "true")
        self.chk_blender_mcp.setEnabled(self.chk_blender.isChecked())
        self._sync_docker_portainer_controls()

        self.edit_portainer_user.setText(c.PORTAINER_USER)
        self.edit_portainer_pass.setText(c.PORTAINER_PASSWORD)
        self.combo_update_sched.setCurrentText(c.AUTO_UPDATE_SCHEDULE)
        self.combo_janitor_sched.setCurrentText(c.JANITOR_WATCHER_INTERVAL)
        self._update_portainer_hint()

        for key, chk in self._app_checks.items():
            chk.setChecked(self.apps_enabled.get(key, False))
        self.edit_custom_apps.setPlainText("\n".join(self.custom_apps))
        self.edit_extra_packages.setPlainText("\n".join(self.extra_packages))

    def _collect_fields_into_config(self) -> GWorkerConfig:
        c = self.cfg
        c.HOSTNAME = self.edit_hostname.text().strip()
        c.USERNAME = self.edit_username.text().strip()
        c.PASSWORD = self.edit_password.text()
        c.SSH_AUTHORIZED_KEY = self.edit_ssh_key.text().strip()
        c.TIMEZONE = self.combo_timezone.currentText().strip() or "UTC"
        c.LOCALE = self.edit_locale.text().strip()
        c.EXTRA_LOCALES = self.edit_extra_locales.text().strip()
        c.KEYMAP = parse_keymap_value(self.combo_keymap.currentText()) or "us"

        c.TARGET_DISK = self.edit_target_disk.text().strip() or "auto"
        c.ROOT_SIZE_GB = str(self.spin_root_gb.value())
        c.HOME_FS = self.combo_home_fs.currentText()
        c.PRESERVE_HOME = "true" if self.chk_preserve_home.isChecked() else "false"

        c.WIFI_SSID = self.edit_wifi_ssid.text().strip()
        c.WIFI_PASSWORD = self.edit_wifi_pass.text()
        c.ENABLE_HEADLESS_RDP = "true" if self.chk_headless_rdp.isChecked() else "false"
        c.HEADLESS_AUTOLOCK = "true" if self.chk_autolock.isChecked() else "false"
        c.RDP_PORT = str(self.spin_rdp_port.value())
        c.DISABLE_AUTO_SUSPEND = self.combo_suspend.currentText()
        c.ENABLE_XCHANGE_SHARE = "true" if self.chk_xchange.isChecked() else "false"
        c.XCHANGE_SHARE_MODE = self.combo_xchange_mode.currentText()

        c.KDE_THEME = self.combo_kde_theme.currentText()
        c.KDE_LAYOUT = self.combo_kde_layout.currentText()
        c.GPU_VENDOR = self.combo_gpu.currentText()
        c.INSTALL_GOOGLE_CHROME = "true" if self.chk_chrome.isChecked() else "false"
        c.INSTALL_GEMINI_APP = "true" if self.chk_gemini_app.isChecked() else "false"
        c.INSTALL_PORTAINER_APP = "true" if self.chk_portainer_app.isChecked() else "false"
        c.INSTALL_DOCKER = "true" if self.chk_docker.isChecked() else "false"
        c.INSTALL_PORTAINER = "true" if self.chk_portainer.isChecked() else "false"
        c.PORTAINER_USER = self.edit_portainer_user.text().strip()
        c.PORTAINER_PASSWORD = self.edit_portainer_pass.text()
        c.INSTALL_ANDROID_DEPS = "true" if self.chk_android_deps.isChecked() else "false"
        c.INSTALL_ANTIGRAVITY_CLI = "true" if self.chk_agy_cli.isChecked() else "false"
        c.INSTALL_APPIMA = "true" if self.chk_appima.isChecked() else "false"
        c.INSTALL_LOCAL_LLM = "true" if self.chk_ollama.isChecked() else "false"
        c.USE_USB_CACHE = "true" if self.chk_usb_cache.isChecked() else "false"
        c.INSTALL_BLENDER = "true" if self.chk_blender.isChecked() else "false"
        c.INSTALL_BLENDER_MCP = "true" if self.chk_blender_mcp.isChecked() else "false"
        c.AUTO_UPDATE_SCHEDULE = self.combo_update_sched.currentText()
        c.JANITOR_WATCHER_INTERVAL = self.combo_janitor_sched.currentText()

        for key, chk in self._app_checks.items():
            self.apps_enabled[key] = chk.isChecked()
        self.custom_apps = [
            ln.strip() for ln in self.edit_custom_apps.toPlainText().splitlines() if ln.strip()
        ]
        self.extra_packages = [
            pkg
            for ln in self.edit_extra_packages.toPlainText().splitlines()
            for tok in ln.replace(",", " ").split()
            if (pkg := sanitize_package_name(tok))
        ]
        return c

    # ==========================================================================
    # Interactive Helpers
    # ==========================================================================
    def _refresh_usb_devices(self) -> None:
        prev = self._selected_usb()
        prev_path = prev.path if prev else None
        self.combo_usb.blockSignals(True)
        self.combo_usb.clear()
        try:
            self.usb_devices = list_usb_devices()
        except Exception as exc:
            self.usb_devices = []
            self.combo_usb.addItem(f"Error listing USB drives: {exc}")
            self.combo_usb.blockSignals(False)
            self._refresh_setup_media_page()
            return
        if not self.usb_devices:
            self.combo_usb.addItem("No removable USB drives detected (plug in a USB stick & click Refresh)")
        else:
            restore_idx = 0
            for idx, dev in enumerate(self.usb_devices):
                self.combo_usb.addItem(dev.display_label, dev)
                if prev_path and dev.path == prev_path:
                    restore_idx = idx
            self.combo_usb.setCurrentIndex(restore_idx)
        self.combo_usb.blockSignals(False)
        self._refresh_setup_media_page()

    def _selected_usb(self) -> UsbDevice | None:
        data = self.combo_usb.currentData()
        return data if isinstance(data, UsbDevice) else None

    def _load_config_from_usb(self) -> None:
        self._refresh_usb_devices()
        if not self.usb_devices:
            QMessageBox.information(
                self,
                "No USB Stick Detected",
                "Plug in a gWorker USB stick (and mount its GWORKER partition in Dolphin), then try again.",
            )
            return

        # Check currently selected USB first, then scan all removable USB drives
        candidates: list[UsbDevice] = []
        selected = self._selected_usb()
        if selected:
            candidates.append(selected)
        for dev in self.usb_devices:
            if dev not in candidates:
                candidates.append(dev)

        conf_path: Path | None = None
        matched_dev: UsbDevice | None = None
        for dev in candidates:
            found = find_mounted_gworker_conf(dev)
            if found:
                conf_path = found
                matched_dev = dev
                break

        if not conf_path or not matched_dev:
            QMessageBox.information(
                self,
                "GWORKER Partition Not Mounted",
                "Mount the GWORKER partition in Dolphin first (click it in Places), then try again.",
            )
            return

        # Pre-select the matched stick on Step 5 as well
        for idx in range(self.combo_usb.count()):
            item_dev = self.combo_usb.itemData(idx)
            if isinstance(item_dev, UsbDevice) and item_dev.path == matched_dev.path:
                self.combo_usb.setCurrentIndex(idx)
                break

        self.cfg = load_config(conf_path)
        self._populate_fields_from_config()
        self._autosave_draft()
        self._refresh_vm_page()
        self._refresh_setup_media_page()
        QMessageBox.information(self, "Loaded", f"Loaded settings from {conf_path}")

    def _current_iso_path(self) -> Path:
        raw = self.edit_iso_path.text().strip()
        return Path(raw) if raw else self.paths.official_iso_path

    def _is_loaded_iso_latest(self) -> bool:
        p = self._current_iso_path()
        return bool(
            self._iso_status is not None
            and self._iso_status.local_path == p
            and self._iso_status.is_latest_verified
            and p.is_file()
        )

    def _update_iso_ui(self) -> None:
        p = self._current_iso_path()
        is_latest = self._is_loaded_iso_latest()

        self.btn_fetch_iso.setEnabled((not self._busy) and (not self._iso_checking) and (not is_latest))
        if is_latest:
            self.btn_fetch_iso.setToolTip("The loaded Arch ISO already matches the latest official SHA-256 checksum.")
        elif self._iso_checking:
            self.btn_fetch_iso.setToolTip("Verifying local Arch ISO against official checksum…")
        else:
            self.btn_fetch_iso.setToolTip("Download or verify the latest official Arch Linux ISO from geo.mirror.pkgbuild.com.")

        if self._iso_checking:
            if p.is_file():
                mib = p.stat().st_size / (1024 * 1024)
                self.lbl_iso_status.setText(f"Verifying <b>{p}</b> ({mib:.0f} MiB) against latest official Arch checksum…")
            return

        if not p.is_file():
            self.lbl_iso_status.setText(
                f"Not downloaded yet ({p}). Click <b>Download / Verify Latest Official Arch ISO</b> "
                "or it will auto-download when writing media."
            )
            return

        mib = p.stat().st_size / (1024 * 1024)
        status = self._iso_status if (self._iso_status and self._iso_status.local_path == p) else None
        if status and status.is_latest_verified:
            self.lbl_iso_status.setText(
                f"<span style='color:#2ecc71;'><b>Up to date (SHA-256 verified):</b></span> <b>{p}</b> ({mib:.0f} MiB)"
            )
        elif status and status.error:
            self.lbl_iso_status.setText(
                f"Ready (could not verify online: {status.error}): <b>{p}</b> ({mib:.0f} MiB)"
            )
        elif status and not status.is_latest_verified:
            self.lbl_iso_status.setText(
                f"<span style='color:#e5c07b;'><b>Newer official Arch ISO available:</b></span> "
                f"<b>{p}</b> ({mib:.0f} MiB) — click to download the latest release."
            )
        else:
            self.lbl_iso_status.setText(f"Ready: <b>{p}</b> ({mib:.0f} MiB)")

    def _cancel_iso_verification(self) -> None:
        self._iso_check_gen += 1
        self._iso_checking = False
        if self._iso_check_thread and self._iso_check_thread.isRunning():
            self._iso_check_thread.cancel_event.set()

    def _start_iso_verification(self) -> None:
        p = self._current_iso_path()
        self._last_checked_iso_path = p
        if not p.is_file():
            self._cancel_iso_verification()
            self._iso_status = None
            if not self._busy:
                self.iso_progress.setVisible(False)
            self._update_iso_ui()
            return

        self._cancel_iso_verification()
        gen = self._iso_check_gen
        self._iso_checking = True
        self._iso_status = None
        if not self._busy:
            self.iso_progress.setRange(0, 0)
            self.iso_progress.setVisible(True)
        self._update_iso_ui()

        t = _IsoCheckThread(gen, p)
        t.progress.connect(lambda done, total, msg, g=gen: self._on_iso_check_progress(g, done, total, msg))
        t.checked.connect(self._on_iso_check_finished)
        self._iso_check_thread = t
        t.start()

    def _on_iso_check_progress(self, gen: int, done: int, total: int, msg: str) -> None:
        if gen != self._iso_check_gen or self._busy:
            return
        self.iso_progress.setVisible(True)
        if total > 0:
            self.iso_progress.setRange(0, 100)
            self.iso_progress.setValue(min(100, int(done * 100 / total)))
        else:
            self.iso_progress.setRange(0, 0)
        self.lbl_iso_status.setText(msg)

    def _on_iso_check_finished(self, gen: int, status: IsoStatus) -> None:
        if gen != self._iso_check_gen:
            return
        self._iso_checking = False
        self._iso_status = status
        if not self._busy:
            self.iso_progress.setVisible(False)
        self._update_iso_ui()

    def _on_iso_path_changed(self) -> None:
        p = self._current_iso_path()
        if p == self._last_checked_iso_path:
            return
        self._iso_status = None
        self._start_iso_verification()

    def _browse_iso(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self, "Select Arch Linux ISO", str(self.paths.out_dir), "ISO Images (*.iso)"
        )
        if chosen:
            self.edit_iso_path.setText(chosen)
            self._on_iso_path_changed()

    def _hash_user_password(self) -> None:
        pw = self.edit_password.text()
        if not pw:
            return
        try:
            hashed = hash_password_sha512(pw)
            self.edit_password.setText(hashed)
            QMessageBox.information(
                self,
                "Password Hashed",
                "Converted to a SHA-512 hash ($6$...). Note: Samba ~/xchange will prompt for a Samba password on first boot when PASSWORD is hashed.",
            )
        except Exception as exc:
            QMessageBox.warning(self, "Hash Failed", str(exc))

    def _import_ssh_key(self) -> None:
        keys = discover_ssh_pubkeys()
        if not keys:
            QMessageBox.information(self, "No SSH Key Found", "No public key found in ~/.ssh/*.pub.")
            return
        name, content = keys[0]
        self.edit_ssh_key.setText(content)
        QMessageBox.information(self, "Imported", f"Imported public key from ~/.ssh/{name}")

    def _sync_docker_portainer_controls(self) -> None:
        docker_on = self.chk_docker.isChecked()
        if not docker_on:
            self.chk_portainer.setChecked(False)
            self.chk_portainer_app.setChecked(False)
        self.chk_portainer.setEnabled(docker_on)
        portainer_on = docker_on and self.chk_portainer.isChecked()
        if not portainer_on:
            self.chk_portainer_app.setChecked(False)
        self.chk_portainer_app.setEnabled(portainer_on)
        self.port_box.setEnabled(portainer_on)

    def _update_portainer_hint(self) -> None:
        pw = self.edit_portainer_pass.text()
        if not pw:
            self.lbl_portainer_len.setText("Blank → Portainer runs with --no-setup-token (manual setup later).")
        elif len(pw) < 12:
            self.lbl_portainer_len.setText(
                f"<span style='color:#e06c75;'>Too short: {len(pw)}/12 characters (Portainer requires ≥ 12).</span>"
            )
        else:
            self.lbl_portainer_len.setText(
                f"<span style='color:#2ecc71;'>Valid ({len(pw)} chars) → Portainer will auto-initialize on Boot #1!</span>"
            )

    def _build_config_summary_html(self, target_desc: str) -> str:
        c = self._collect_fields_into_config()
        errs = validate_config(c)
        err_html = ""
        if errs:
            bullets = "".join(f"<li>{e}</li>" for e in errs)
            err_html = f"<p style='color:#e06c75;'><b>Fix before proceeding:</b><ul>{bullets}</ul></p>"

        enabled_app_names = [s.display_name for s in BUILTIN_APPS if self.apps_enabled.get(s.key)]
        if self.custom_apps:
            enabled_app_names.append(f"+{len(self.custom_apps)} custom")
        extra_pkgs_txt = ", ".join(self.extra_packages) if self.extra_packages else "none"
        blender_desc = (
            f"yes ({'with MCP' if c.INSTALL_BLENDER_MCP == 'true' else 'no MCP'})"
            if c.INSTALL_BLENDER == "true"
            else "no"
        )
        return (
            f"<b>Target:</b> {target_desc}<br>"
            f"<b>Boot ISO:</b> <code>{self.edit_iso_path.text().strip()}</code><br>"
            f"<b>System:</b> {c.HOSTNAME} · user <code>{c.USERNAME}</code> · {c.LOCALE} (+{c.EXTRA_LOCALES}) · {c.KEYMAP} · {c.TIMEZONE}<br>"
            f"<b>Disk:</b> {c.TARGET_DISK} · / = {c.ROOT_SIZE_GB} GiB Btrfs · /home = {c.HOME_FS} · preserve /home = {c.PRESERVE_HOME}<br>"
            f"<b>Remote & LAN:</b> KRDP={c.ENABLE_HEADLESS_RDP} (port {c.RDP_PORT}) · ~/xchange={c.ENABLE_XCHANGE_SHARE} ({c.XCHANGE_SHARE_MODE}) · USB cache={c.USE_USB_CACHE}<br>"
            f"<b>Optional Stack:</b> Blender={blender_desc} · Ollama={c.INSTALL_LOCAL_LLM} · Extra Arch pkgs={extra_pkgs_txt}<br>"
            f"<b>Apps in ~/Apps:</b> {', '.join(enabled_app_names) or 'none'}"
            f"{err_html}"
        )

    def _refresh_vm_page(self) -> None:
        tgt_desc = f"VM Image: <code>{self.paths.vm_usb_image_path}</code> ({self.spin_img_mb.value()} MiB sparse)"
        self.lbl_vm_summary.setText(self._build_config_summary_html(tgt_desc))

        vm = check_vm_capabilities()
        vm_cache = inspect_vm_image_cache(self.paths.vm_usb_image_path)
        if vm.ready:
            kvm_txt = "KVM hardware acceleration enabled" if vm.has_kvm else "software emulation (no /dev/kvm)"
            if not vm_cache.image_exists:
                img_txt = "No VM image built yet — click <b>1. Build / Update VM Image</b> first."
            elif not vm_cache.has_cache_partition or vm_cache.image_mib < self.spin_img_mb.value():
                img_txt = (
                    f"<span style='color:#e5c07b;'>VM image ({vm_cache.image_mib} MiB) has no GWORK_CACHE yet — "
                    f"click <b>1. Build / Update VM Image</b> to upgrade to {self.spin_img_mb.value()} MiB with persistent cache.</span>"
                )
            elif vm_cache.has_cached_data:
                img_txt = (
                    f"<span style='color:#2ecc71;'>VM image ready ({vm_cache.image_mib} MiB sparse · "
                    f"GWORK_CACHE: {vm_cache.cached_items} cached files, ~{vm_cache.used_mib} MiB — ready to pre-fill USB on Step 5).</span>"
                )
            else:
                img_txt = (
                    f"VM image ready ({vm_cache.image_mib} MiB sparse · "
                    "GWORK_CACHE empty — run <b>2. Start Fresh VM Install</b> to warm cache)."
                )
            self.lbl_vm_status.setText(f"QEMU + OVMF UEFI ready ({kvm_txt}).<br>{img_txt}")
        else:
            self.lbl_vm_status.setText(f"<span style='color:#e5c07b;'>{vm.missing_hint}</span>")
        self.btn_vm_install.setEnabled(vm.ready and not self._busy)
        self.btn_vm_boot.setEnabled(vm.ready and not self._busy)

    def _refresh_setup_media_page(self) -> None:
        is_payload_only = self.rb_usb_payload.isChecked()
        vm_cache = inspect_vm_image_cache(self.paths.vm_usb_image_path)
        if vm_cache.has_cached_data:
            self.chk_seed_from_vm.setText(
                f"Pre-fill USB GWORK_CACHE from VM test image ({vm_cache.cached_items} cached files, ~{vm_cache.used_mib} MiB)"
            )
            self.chk_seed_from_vm.setEnabled(not is_payload_only)
            if not self._seed_vm_cache_initialized:
                self.chk_seed_from_vm.setChecked(True)
                self._seed_vm_cache_initialized = True
        else:
            self.chk_seed_from_vm.setText(
                "Pre-fill USB GWORK_CACHE from VM test image (no cached files in VM image yet)"
            )
            self.chk_seed_from_vm.setChecked(False)
            self.chk_seed_from_vm.setEnabled(False)
            self._seed_vm_cache_initialized = False

        dev = self._selected_usb()
        can_update_presets = bool(dev and dev.has_gworker_payload and not self._busy)
        self.btn_update_presets_usb.setEnabled(can_update_presets)
        if can_update_presets:
            self.btn_update_presets_usb.setToolTip(
                f"Rewrite only presets (gworker.conf, apps.txt, packages.txt) on {dev.path} — Boot & GWORK_CACHE untouched."
            )
        else:
            self.btn_update_presets_usb.setToolTip(
                "Plug in and select an existing gWorker USB stick to update presets only."
            )

        if dev:
            mode_txt = "Scripts & presets quick update" if is_payload_only else "Full 3-partition USB stick"
            tgt_desc = f"{dev.display_label} — <i>{mode_txt}</i>"
        else:
            tgt_desc = "<span style='color:#e06c75;'>No USB drive selected!</span>"
        self.lbl_usb_summary.setText(self._build_config_summary_html(tgt_desc))

    # ==========================================================================
    # Background Tasks (ISO Fetch, Upstream Check, Build VM Image, Write USB)
    # ==========================================================================
    def _active_log_view(self) -> QPlainTextEdit:
        if self._active_task_target == "vm":
            return self.vm_log_view
        return self.usb_log_view

    def _set_busy(self, busy: bool, target: str = "") -> None:
        self._busy = busy
        if busy:
            self._active_task_target = target
        self._update_iso_ui()
        self.btn_load_from_usb_p1.setEnabled(not busy)
        self.btn_load_from_usb_p5.setEnabled(not busy)
        self.btn_build_vm_image.setEnabled(not busy)
        self.btn_vm_save_only.setEnabled(not busy)
        self.btn_vm_cancel.setEnabled(busy)
        self.btn_write_usb.setEnabled(not busy)
        self.btn_usb_save_only.setEnabled(not busy)
        dev = self._selected_usb()
        self.btn_update_presets_usb.setEnabled(bool(dev and dev.has_gworker_payload and not busy))
        self.btn_usb_cancel.setEnabled(busy)
        self.vm_progress.setVisible(busy and self._active_task_target == "vm")
        self.usb_progress.setVisible(busy and self._active_task_target == "usb")
        if not busy:
            self._active_task_target = ""

    def _start_worker(
        self,
        fn: Callable,
        on_done: Callable[[str], None] | None = None,
        target: str = "",
    ) -> None:
        if self._worker and self._worker.isRunning():
            return
        self._set_busy(True, target=target)
        log_widget = self._active_log_view()
        w = _WorkerThread(fn)
        w.log_line.connect(log_widget.appendPlainText)
        w.progress.connect(self._on_progress)
        w.finished_ok.connect(lambda msg: self._on_worker_done(msg, on_done, log_widget))
        w.failed.connect(lambda err: self._on_worker_failed(err, log_widget))
        self._worker = w
        w.start()

    def _on_progress(self, done: int, total: int, msg: str) -> None:
        self.iso_progress.setVisible(True)
        if total > 0:
            self.iso_progress.setRange(0, 100)
            self.iso_progress.setValue(min(100, int(done * 100 / total)))
        else:
            self.iso_progress.setRange(0, 0)
        self.lbl_iso_status.setText(msg)

    def _on_worker_done(
        self,
        msg: str,
        cb: Callable[[str], None] | None,
        log_widget: QPlainTextEdit,
    ) -> None:
        self._set_busy(False)
        self.iso_progress.setVisible(False)
        log_widget.appendPlainText(f"[DONE] {msg}")
        self._update_iso_ui()
        self._refresh_usb_devices()
        self._refresh_vm_page()
        self._refresh_setup_media_page()
        if cb:
            cb(msg)
        p = self._current_iso_path()
        if (
            p.is_file()
            and not self._is_loaded_iso_latest()
            and not self._iso_checking
            and (
                self._iso_status is None
                or self._iso_status.local_path != p
                or not self._iso_status.exists
                or self._iso_status.size_bytes != p.stat().st_size
            )
        ):
            self._start_iso_verification()

    def _on_worker_failed(self, err: str, log_widget: QPlainTextEdit) -> None:
        self._set_busy(False)
        self.iso_progress.setVisible(False)
        log_widget.appendPlainText(f"[ERROR] {err}")
        self._refresh_vm_page()
        self._refresh_setup_media_page()
        QMessageBox.critical(self, "Task Failed", err)

    def _cancel_running_task(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel_event.set()
            self._active_log_view().appendPlainText("[INFO] Cancelling task…")

    def _fetch_official_iso(self) -> None:
        self._cancel_iso_verification()
        dest = self._current_iso_path()

        def _task(log, prog, cancel) -> str:
            path = ensure_official_arch_iso(dest, progress_cb=prog, cancel_event=cancel)
            return f"Official Arch ISO ready: {path}"

        def _on_iso_ready(msg: str) -> None:
            if dest.is_file():
                self._iso_status = IsoStatus(
                    local_path=dest,
                    exists=True,
                    size_bytes=dest.stat().st_size,
                    expected_sha256="",
                    is_latest_verified=True,
                )
                self._last_checked_iso_path = dest
            self._update_iso_ui()
            QMessageBox.information(self, "Arch ISO Ready", msg)

        self._start_worker(_task, _on_iso_ready, target="iso")

    def _check_upstream_versions(self) -> None:
        self._collect_fields_into_config()
        self.lbl_upstream_preview.setText("Checking live upstream releases…")

        def _task(_log, _prog, _cancel) -> str:
            items = resolve_upstream_app_urls(
                include_chrome=self.cfg.INSTALL_GOOGLE_CHROME == "true",
                enabled_apps=self.apps_enabled,
            )
            if not items:
                return "Could not resolve upstream versions (check network)."
            return " | ".join(f"{name}: {fname}" for name, fname, _url in items)

        self._start_worker(_task, lambda m: self.lbl_upstream_preview.setText(m), target="")

    def _open_add_app_wizard(self) -> None:
        self._collect_fields_into_config()
        base_pkgs = load_base_packages(self.paths.packages_txt)
        # Also include optional Arch packages toggled on Step 3 (Docker, Blender, Ollama, Android deps)
        effective_base = set(base_pkgs)
        if self.chk_docker.isChecked():
            effective_base.update({"docker", "docker-compose", "docker-buildx"})
        if self.chk_blender.isChecked():
            effective_base.update({"blender", "libdecor"})
        if self.chk_ollama.isChecked():
            effective_base.update({"ollama", "ollama-vulkan", "ollama-cuda"})
        if self.chk_android_deps.isChecked():
            effective_base.update({"jdk21-openjdk", "android-tools", "qemu-desktop", "libvirt"})

        enabled_app_sources = {k.lower() for k, on in self.apps_enabled.items() if on}
        enabled_app_sources.update(ln.split("|", 1)[0].strip().lower() for ln in self.custom_apps)

        dlg = AddAppWizardDialog(
            self,
            base_packages=effective_base,
            extra_packages=set(self.extra_packages),
            enabled_app_sources=enabled_app_sources,
        )
        if dlg.exec() != AddAppWizardDialog.DialogCode.Accepted:
            return
        entries = dlg.chosen_entries or ([(dlg.chosen_manifest, dlg.chosen_entry)] if dlg.chosen_entry else [])
        if not entries:
            return

        existing_app_sources = {ln.split("|", 1)[0].strip().lower() for ln in self.custom_apps}
        already_in_base: list[str] = []
        changed = False

        for manifest, raw_entry in entries:
            entry = raw_entry.strip()
            if not entry:
                continue
            if manifest == "packages.txt":
                pkg = sanitize_package_name(entry)
                if not pkg:
                    continue
                if pkg in base_pkgs:
                    already_in_base.append(pkg)
                    continue
                if pkg not in self.extra_packages:
                    self.extra_packages.append(pkg)
                    changed = True
            else:
                new_source = entry.split("|", 1)[0].strip().lower()
                if new_source not in existing_app_sources:
                    self.custom_apps.append(entry)
                    existing_app_sources.add(new_source)
                    changed = True

        if changed:
            self.edit_extra_packages.setPlainText("\n".join(self.extra_packages))
            self.edit_custom_apps.setPlainText("\n".join(self.custom_apps))
            self._autosave_draft()

        if already_in_base:
            QMessageBox.information(
                self,
                "Already Included",
                f"Already part of gWorker's base packages.txt: {', '.join(already_in_base)}",
            )

    def _autosave_draft(self) -> None:
        """Silently persist current form presets to disk so reopening restores user settings."""
        try:
            c = self._collect_fields_into_config()
            save_config(c, self.paths.gworker_conf, template=self.paths.gworker_conf_example)
            save_apps_manifest(self.paths.apps_txt, self.apps_enabled, self.custom_apps)
            save_extra_packages(self.paths.packages_txt, self.extra_packages)
        except OSError:
            pass

    def _save_all_configs(self, quiet: bool = False) -> bool:
        c = self._collect_fields_into_config()
        errs = validate_config(c)
        if errs:
            QMessageBox.warning(self, "Invalid Configuration", "\n".join(errs))
            return False
        save_config(c, self.paths.gworker_conf, template=self.paths.gworker_conf_example)
        save_apps_manifest(self.paths.apps_txt, self.apps_enabled, self.custom_apps)
        save_extra_packages(self.paths.packages_txt, self.extra_packages)
        if not quiet:
            QMessageBox.information(
                self,
                "Saved",
                f"Saved:\n• {self.paths.gworker_conf}\n• {self.paths.apps_txt}\n• {self.paths.packages_txt}",
            )
        return True

    def _run_build_vm_image(self) -> None:
        if not self._save_all_configs(quiet=True):
            return

        iso_path = self._current_iso_path()
        target = str(self.paths.vm_usb_image_path)
        reply = QMessageBox.question(
            self,
            "Build / Update VM Image",
            f"Create or update the local VM test image:\n{target} ({self.spin_img_mb.value()} MiB sparse)\n\nProceed?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.vm_log_view.clear()
        cmd = build_make_usb_cmd(
            self.paths,
            "image",
            target,
            iso_path=iso_path if iso_path.is_file() else None,
            clear_cache=False,
            overwrite_config=True,
            image_size_mb=self.spin_img_mb.value(),
            use_pkexec=True,
        )
        self.vm_log_view.appendPlainText(f"$ {' '.join(cmd)}\n")

        def _task(log, _prog, cancel) -> str:
            rc = run_streaming_command(cmd, on_line=log, cancel_event=cancel, cwd=self.paths.repo_root)
            if rc != 0:
                raise RuntimeError(f"make-usb.sh exited with code {rc}")
            return f"VM image ready: {target}"

        self._start_worker(_task, lambda m: QMessageBox.information(self, "VM Image Ready", m), target="vm")

    def _run_update_presets_usb(self) -> None:
        if not self._save_all_configs(quiet=True):
            return

        dev = self._selected_usb()
        if not dev or not dev.has_gworker_payload:
            QMessageBox.warning(
                self,
                "No gWorker Stick Selected",
                "Plug in an existing gWorker USB stick, click Refresh, and select it first.",
            )
            return

        reply = QMessageBox.question(
            self,
            "Update Presets on Stick",
            f"Rewrite presets (gworker.conf, apps.txt, packages.txt) on:\n{dev.display_label}\n\n"
            "Boot ISO, installer scripts, and Partition 3 (GWORK_CACHE) will NOT be touched.\n\nContinue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.usb_log_view.clear()
        # Fast path: if Partition 2 (GWORKER) is already mounted & writable, copy directly without pkexec!
        mounted_mp = write_presets_to_mounted_stick(dev, self.paths.payload_dir)
        if mounted_mp is not None:
            self.usb_log_view.appendPlainText(
                f"[ OK ] Updated gworker.conf, apps.txt, and packages.txt directly on {mounted_mp} (synced).\n"
                "[DONE] Presets updated on USB stick (Boot, scripts & GWORK_CACHE untouched)."
            )
            QMessageBox.information(
                self,
                "Presets Updated",
                f"Successfully updated presets on {dev.path} ({mounted_mp}).\n\n"
                "You can safely eject the stick and boot your target PC.",
            )
            return

        # Fallback: mount Partition 2 cleanly via make-usb.sh --update-config
        cmd = build_make_usb_cmd(
            self.paths,
            "update-config",
            dev.path,
            use_pkexec=True,
        )
        self.usb_log_view.appendPlainText(f"$ {' '.join(cmd)}\n")

        def _task(log, _prog, cancel) -> str:
            rc = run_streaming_command(cmd, on_line=log, cancel_event=cancel, cwd=self.paths.repo_root)
            if rc != 0:
                raise RuntimeError(f"make-usb.sh exited with code {rc}")
            return f"Updated presets on {dev.path}"

        self._start_worker(
            _task,
            lambda m: QMessageBox.information(
                self,
                "Presets Updated",
                f"{m}\n\nBoot ISO, scripts, and GWORK_CACHE were not touched.",
            ),
            target="usb",
        )

    def _run_write_usb(self) -> None:
        if not self._save_all_configs(quiet=True):
            return

        dev = self._selected_usb()
        if not dev:
            QMessageBox.warning(self, "No USB Drive", "Please plug in and select a removable USB drive first.")
            return

        iso_path = self._current_iso_path()
        target = dev.path
        seed_from: Path | None = None
        if self.rb_usb_payload.isChecked():
            mode = "update-payload"
            prompt_msg = (
                f"Update Partition 2 (GWORKER) on {dev.display_label}?\n"
                "Partition 1 (Boot) and Partition 3 (GWORK_CACHE) will NOT be touched."
            )
        else:
            mode = "device"
            if dev.has_gwork_cache and not self.chk_clear_cache.isChecked():
                cache_note = "Partition 3 (GWORK_CACHE) will be PRESERVED."
            else:
                cache_note = "ALL partitions on this USB stick will be ERASED!"
            if self.chk_seed_from_vm.isEnabled() and self.chk_seed_from_vm.isChecked():
                seed_from = self.paths.vm_usb_image_path
                cache_note += "\nCached Arch packages & apps from the VM test image will be copied into USB GWORK_CACHE."
            prompt_msg = f"Write gWorker media to:\n{dev.display_label}\n\n{cache_note}\n\nContinue?"

        reply = QMessageBox.question(
            self,
            "Confirm USB Write",
            prompt_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.usb_log_view.clear()
        cmd = build_make_usb_cmd(
            self.paths,
            mode,
            target,
            iso_path=iso_path if iso_path.is_file() else None,
            clear_cache=self.chk_clear_cache.isChecked(),
            overwrite_config=True,
            image_size_mb=self.spin_img_mb.value(),
            seed_cache_from=seed_from,
            use_pkexec=True,
        )
        self.usb_log_view.appendPlainText(f"$ {' '.join(cmd)}\n")

        def _task(log, _prog, cancel) -> str:
            rc = run_streaming_command(cmd, on_line=log, cancel_event=cancel, cwd=self.paths.repo_root)
            if rc != 0:
                raise RuntimeError(f"make-usb.sh exited with code {rc}")
            return f"Successfully updated {target}"

        self._start_worker(_task, lambda m: QMessageBox.information(self, "USB Media Ready", m), target="usb")

    def _launch_vm(self, action: str) -> None:
        if action == "reset-and-install" and not self.paths.vm_usb_image_path.is_file():
            QMessageBox.information(
                self,
                "Build VM Image First",
                "Click '1. Build / Update VM Image' above before starting a fresh VM install.",
            )
            return
        if action == "boot-disk" and not self.paths.vm_target_disk.is_file():
            QMessageBox.information(
                self,
                "No Installed VM Found",
                "No installed virtual machine disk exists yet.\n\n"
                "Please set up the VM first:\n"
                "1. Click '1. Build / Update VM Image'\n"
                "2. Click '2. Start Fresh VM Install' and let the installation complete.",
            )
            return
        cmd = build_vm_cmd(self.paths, action)
        self.vm_log_view.appendPlainText(f"$ {' '.join(cmd)}  (launching QEMU window…)")
        subprocess.Popen(cmd, cwd=str(self.paths.repo_root))
