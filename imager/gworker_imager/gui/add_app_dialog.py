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
    """Interactive dialog to search and check one or more verified Linux app sources."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        base_packages: set[str] | None = None,
        extra_packages: set[str] | None = None,
        enabled_app_sources: set[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add App Wizard — gWorker Imager")
        self.resize(740, 540)
        self.setMinimumSize(620, 460)

        self._base_packages: set[str] = {p.lower() for p in (base_packages or set())}
        self._extra_packages: set[str] = {p.lower() for p in (extra_packages or set())}
        self._enabled_app_sources: set[str] = {s.lower() for s in (enabled_app_sources or set())}
        self._thread: _DiscoveryThread | None = None
        self._updating_preview: bool = False
        self.chosen_entries: list[tuple[str, str]] = []
        self.chosen_manifest: str = ""
        self.chosen_entry: str = ""

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        intro = QLabel(
            "Enter an app name to find verified Linux x86_64 sources ranked by your preferences:<br>"
            "<b>1. Direct Distributor</b> → <b>2. Official Arch Repo (no AUR)</b> → <b>3. AppImage</b> "
            "(Snap &amp; Flatpak excluded). Check one or multiple items (e.g. an app + its plugins) to add them in one go."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(intro)

        # Search input row
        search_row = QHBoxLayout()
        self.edit_query = QLineEdit()
        self.edit_query.setPlaceholderText("e.g. GIMP, Thunderbird, LibreOffice, Obsidian, KeePassXC, Signal…")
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

        # Checkable ranked candidate list
        self.list_results = QListWidget()
        self.list_results.setWordWrap(True)
        self.list_results.setSpacing(4)
        self.list_results.itemChanged.connect(lambda _item: self._refresh_selection_summary())
        self.list_results.itemDoubleClicked.connect(self._toggle_item_check)
        layout.addWidget(self.list_results, 1)

        # Selection summary & single-entry override preview
        self.lbl_target_manifest = QLabel("Selected: —")
        self.lbl_target_manifest.setWordWrap(True)
        self.lbl_target_manifest.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.lbl_target_manifest)

        self.edit_entry = QLineEdit()
        self.edit_entry.setPlaceholderText("Checked entry preview (editable when 1 item is checked)…")
        self.edit_entry.textChanged.connect(self._on_entry_edited)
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
        self._refresh_selection_summary()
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
        self.list_results.blockSignals(True)
        self.list_results.clear()

        if not result.candidates:
            self.list_results.blockSignals(False)
            self._refresh_selection_summary()
            note_txt = (" " + " | ".join(result.notes)) if result.notes else ""
            self.lbl_status.setText(
                f"No verified Direct, Official Arch, or AppImage sources found for '{result.query}'.{note_txt}"
            )
            return

        first_selectable_row: int | None = None
        already_count = 0
        for idx, cand in enumerate(result.candidates):
            ver_part = f"  v{cand.version}" if cand.version else ""
            via_part = "  [agy AI]" if cand.via_agy else ""
            dest_label = "packages.txt (pacman)" if cand.target_manifest == "packages.txt" else "apps.txt (appima)"
            included_reason = self._already_included_reason(cand)

            if included_reason:
                already_count += 1
                text = (
                    f"✓ [{included_reason}]  {cand.title}{ver_part}\n"
                    f"    {cand.description}"
                )
                item = QListWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsUserCheckable)
                item.setData(Qt.ItemDataRole.UserRole, cand)
            else:
                text = (
                    f"[{cand.badge}]  {cand.title}{ver_part}{via_part}\n"
                    f"    → {dest_label}: {cand.install_entry}\n"
                    f"    {cand.description}"
                )
                item = QListWidgetItem(text)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                if first_selectable_row is None:
                    first_selectable_row = idx
                    item.setCheckState(Qt.CheckState.Checked)
                else:
                    item.setCheckState(Qt.CheckState.Unchecked)
                item.setData(Qt.ItemDataRole.UserRole, cand)
            self.list_results.addItem(item)

        self.list_results.setCurrentRow(first_selectable_row if first_selectable_row is not None else 0)
        self.list_results.blockSignals(False)
        self._refresh_selection_summary()

        if first_selectable_row is None and already_count > 0:
            status_parts = [f"'{result.query}' is already included in your gWorker configuration!"]
        else:
            status_parts = [
                f"Found {len(result.candidates)} option(s) for '{result.query}'"
                + (f" ({already_count} already included)" if already_count else "")
                + " — check any items you want to add."
            ]
        if result.notes:
            status_parts.append(" · ".join(result.notes))
        self.lbl_status.setText("  ".join(status_parts))

    def _already_included_reason(self, cand: AppCandidate) -> str:
        if cand.target_manifest == "packages.txt":
            pkg = cand.install_entry.strip().lower()
            if pkg in self._base_packages:
                return "Already included in gWorker base"
            if pkg in self._extra_packages:
                return "Already in your Extra Arch packages"
        else:
            src = cand.install_entry.split("|", 1)[0].strip().lower()
            if src in self._enabled_app_sources:
                return "Already in your apps.txt"
        return ""

    def _on_search_failed(self, err: str) -> None:
        self._set_searching(False)
        self.lbl_status.setText(f"Search failed: {err}")

    def _toggle_item_check(self, item: QListWidgetItem) -> None:
        if not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            return
        new_state = (
            Qt.CheckState.Unchecked
            if item.checkState() == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )
        item.setCheckState(new_state)

    def _checked_candidates(self) -> list[AppCandidate]:
        checked: list[AppCandidate] = []
        for i in range(self.list_results.count()):
            item = self.list_results.item(i)
            if (item.flags() & Qt.ItemFlag.ItemIsUserCheckable) and item.checkState() == Qt.CheckState.Checked:
                cand = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(cand, AppCandidate):
                    checked.append(cand)
        return checked

    def _refresh_selection_summary(self) -> None:
        checked = self._checked_candidates()
        self._updating_preview = True
        try:
            if not checked:
                self.lbl_target_manifest.setText("Selected: <i>check one or more items above</i>")
                self.edit_entry.clear()
                self.edit_entry.setReadOnly(True)
                self.btn_add.setText("Add Selected App")
                self.btn_add.setEnabled(False)
            elif len(checked) == 1:
                cand = checked[0]
                if cand.target_manifest == "packages.txt":
                    self.lbl_target_manifest.setText(
                        "Target: <b>payload/packages.txt</b> (Official Arch repo — installed via pacstrap &amp; updated by gworker-update)"
                    )
                else:
                    self.lbl_target_manifest.setText(
                        "Target: <b>payload/apps.txt</b> (Portable app — installed into ~/Apps &amp; managed by appima)"
                    )
                self.edit_entry.setReadOnly(False)
                self.edit_entry.setText(cand.install_entry)
                self.btn_add.setText("Add Selected App")
                self.btn_add.setEnabled(bool(cand.install_entry.strip()))
            else:
                pkg_entries = [c.install_entry for c in checked if c.target_manifest == "packages.txt"]
                app_entries = [c.title for c in checked if c.target_manifest == "apps.txt"]
                parts: list[str] = []
                if pkg_entries:
                    parts.append(f"<b>packages.txt:</b> {', '.join(pkg_entries)}")
                if app_entries:
                    parts.append(f"<b>apps.txt:</b> {', '.join(app_entries)}")
                self.lbl_target_manifest.setText(f"Selected ({len(checked)} items): " + " · ".join(parts))
                self.edit_entry.setReadOnly(True)
                self.edit_entry.setText(" | ".join(c.install_entry for c in checked))
                self.btn_add.setText(f"Add {len(checked)} Selected Apps")
                self.btn_add.setEnabled(True)
        finally:
            self._updating_preview = False

    def _on_entry_edited(self) -> None:
        if self._updating_preview:
            return
        checked = self._checked_candidates()
        if len(checked) == 1:
            self.btn_add.setEnabled(bool(self.edit_entry.text().strip()))

    def _accept_selected(self) -> None:
        checked = self._checked_candidates()
        if not checked:
            return
        if len(checked) == 1:
            entry = self.edit_entry.text().strip()
            if not entry:
                return
            self.chosen_entries = [(checked[0].target_manifest, entry)]
        else:
            self.chosen_entries = [(c.target_manifest, c.install_entry.strip()) for c in checked if c.install_entry.strip()]

        if not self.chosen_entries:
            return
        self.chosen_manifest, self.chosen_entry = self.chosen_entries[0]
        self.accept()
