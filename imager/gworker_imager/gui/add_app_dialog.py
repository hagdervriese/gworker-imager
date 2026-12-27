"""Guided 'Add App Wizard' dialog for gWorker Imager Step 3 (Additional Apps)."""

from __future__ import annotations

import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gworker_imager.core.app_discovery import (
    AppCandidate,
    DiscoveryResult,
    discover_app_sources,
    find_agy_cli,
)


class _DiscoveryThread(QThread):
    status_changed = Signal(str)
    finished_result = Signal(object)
    failed = Signal(str)

    def __init__(self, query: str, use_agy: bool) -> None:
        super().__init__()
        self._query = query
        self._use_agy = use_agy
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            res = discover_app_sources(
                self._query,
                use_agy=self._use_agy,
                status_cb=self.status_changed.emit,
                cancel_event=self.cancel_event,
            )
            if not self.cancel_event.is_set():
                self.finished_result.emit(res)
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.failed.emit(str(exc))


class AddAppWizardDialog(QDialog):
    """Interactive dialog to search and pick verified Linux app sources in priority order."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add App Wizard — gWorker Imager")
        self.resize(720, 520)
        self.setMinimumSize(600, 440)

        self._thread: _DiscoveryThread | None = None
        self._selected_candidate: AppCandidate | None = None
        self.chosen_manifest: str = ""
        self.chosen_entry: str = ""

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        intro = QLabel(
            "Enter an app name to find verified Linux x86_64 sources ranked by your preferences:<br>"
            "<b>1. Direct Distributor</b> → <b>2. Official Arch Repo (no AUR)</b> → <b>3. AppImage</b> "
            "(Snap &amp; Flatpak excluded)."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(intro)

        # Search input row
        search_row = QHBoxLayout()
        self.edit_query = QLineEdit()
        self.edit_query.setPlaceholderText("e.g. Thunderbird, LibreOffice, Obsidian, KeePassXC, GIMP, Signal…")
        self.edit_query.returnPressed.connect(self._start_search)
        self.btn_search = QPushButton("Find Sources")
        self.btn_search.setStyleSheet("font-weight: bold; padding: 5px 14px;")
        self.btn_search.clicked.connect(self._start_search)
        search_row.addWidget(self.edit_query, 1)
        search_row.addWidget(self.btn_search)
        layout.addLayout(search_row)

        # Optional agy AI research toggle
        agy_path = find_agy_cli()
        self.chk_use_agy = QCheckBox(
            "Also ask agy AI for direct distributor downloads (optional — verifies all results)"
        )
        if agy_path:
            self.chk_use_agy.setChecked(True)
            self.chk_use_agy.setToolTip(f"Using Antigravity CLI at {agy_path}")
        else:
            self.chk_use_agy.setChecked(False)
            self.chk_use_agy.setEnabled(False)
            self.chk_use_agy.setToolTip(
                "Antigravity CLI (agy) not found — using built-in Official Arch & GitHub lookup."
            )
        layout.addWidget(self.chk_use_agy)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setVisible(False)
        layout.addWidget(self.progress)

        self.lbl_status = QLabel("Type an app name and press Enter or click Find Sources.")
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

        # Ranked candidate list
        self.list_results = QListWidget()
        self.list_results.setWordWrap(True)
        self.list_results.setSpacing(4)
        self.list_results.currentItemChanged.connect(self._on_selection_changed)
        self.list_results.itemDoubleClicked.connect(lambda _item: self._accept_selected())
        layout.addWidget(self.list_results, 1)

        # Selected entry preview
        self.lbl_target_manifest = QLabel("Target: —")
        self.lbl_target_manifest.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.lbl_target_manifest)

        self.edit_entry = QLineEdit()
        self.edit_entry.setPlaceholderText("Selected install entry will appear here…")
        self.edit_entry.textChanged.connect(self._update_add_button)
        layout.addWidget(self.edit_entry)

        # Bottom action buttons
        btn_row = QHBoxLayout()
        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        self.btn_add = QPushButton("Add Selected App")
        self.btn_add.setStyleSheet("font-weight: bold; padding: 6px 16px;")
        self.btn_add.setEnabled(False)
        self.btn_add.clicked.connect(self._accept_selected)
        btn_row.addStretch()
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(self.btn_add)
        layout.addLayout(btn_row)

        self.edit_query.setFocus()

    def _cancel_active_search(self) -> None:
        if self._thread and self._thread.isRunning():
            self._thread.cancel_event.set()
            self._thread.wait(1500)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._cancel_active_search()
        super().closeEvent(event)

    def reject(self) -> None:
        self._cancel_active_search()
        super().reject()

    def _set_searching(self, searching: bool) -> None:
        self.btn_search.setEnabled(not searching)
        self.edit_query.setEnabled(not searching)
        self.progress.setVisible(searching)

    def _start_search(self) -> None:
        query = self.edit_query.text().strip()
        if not query:
            self.lbl_status.setText("Please enter an application name first.")
            return

        self._cancel_active_search()
        self.list_results.clear()
        self._selected_candidate = None
        self.edit_entry.clear()
        self.lbl_target_manifest.setText("Target: —")
        self._update_add_button()
        self._set_searching(True)
        self.lbl_status.setText(f"Searching sources for '{query}'…")

        t = _DiscoveryThread(query, use_agy=self.chk_use_agy.isChecked())
        t.status_changed.connect(self.lbl_status.setText)
        t.finished_result.connect(self._on_search_done)
        t.failed.connect(self._on_search_failed)
        self._thread = t
        t.start()

    def _on_search_done(self, result: DiscoveryResult) -> None:
        self._set_searching(False)
        self.list_results.clear()

        if not result.candidates:
            note_txt = (" " + " | ".join(result.notes)) if result.notes else ""
            self.lbl_status.setText(
                f"No verified Direct, Official Arch, or AppImage sources found for '{result.query}'.{note_txt}"
            )
            return

        for cand in result.candidates:
            ver_part = f"  v{cand.version}" if cand.version else ""
            via_part = "  [agy AI]" if cand.via_agy else ""
            dest_label = "packages.txt (pacman)" if cand.target_manifest == "packages.txt" else "apps.txt (appima)"
            text = (
                f"[{cand.badge}]  {cand.title}{ver_part}{via_part}\n"
                f"    → {dest_label}: {cand.install_entry}\n"
                f"    {cand.description}"
            )
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, cand)
            self.list_results.addItem(item)

        self.list_results.setCurrentRow(0)
        status_parts = [f"Found {len(result.candidates)} verified option(s) for '{result.query}'."]
        if result.notes:
            status_parts.append(" · ".join(result.notes))
        self.lbl_status.setText("  ".join(status_parts))

    def _on_search_failed(self, err: str) -> None:
        self._set_searching(False)
        self.lbl_status.setText(f"Search failed: {err}")

    def _on_selection_changed(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if current is None:
            self._selected_candidate = None
            self.lbl_target_manifest.setText("Target: —")
            self.edit_entry.clear()
            self._update_add_button()
            return
        cand = current.data(Qt.ItemDataRole.UserRole)
        if not isinstance(cand, AppCandidate):
            return
        self._selected_candidate = cand
        if cand.target_manifest == "packages.txt":
            self.lbl_target_manifest.setText(
                "Target: <b>payload/packages.txt</b> (Official Arch repo — installed via pacstrap &amp; updated by gworker-update)"
            )
        else:
            self.lbl_target_manifest.setText(
                "Target: <b>payload/apps.txt</b> (Portable app — installed into ~/Apps &amp; managed by appima)"
            )
        self.edit_entry.setText(cand.install_entry)
        self._update_add_button()

    def _update_add_button(self) -> None:
        self.btn_add.setEnabled(self._selected_candidate is not None and bool(self.edit_entry.text().strip()))

    def _accept_selected(self) -> None:
        if not self._selected_candidate:
            return
        entry = self.edit_entry.text().strip()
        if not entry:
            return
        self.chosen_manifest = self._selected_candidate.target_manifest
        self.chosen_entry = entry
        self.accept()
