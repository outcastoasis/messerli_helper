from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from app.models.sync import DayInspectionResult
from app.integrations.messerli_web.models import RemoteTimeEntry


class SyncPreviewDialog(QDialog):
    OPEN_STATUSES = {"", "STATUS_OFFEN", "OFFEN", "OPEN"}

    def __init__(
        self,
        inspection: DayInspectionResult,
        allow_execute: bool,
        parent=None,
        *,
        allow_delete: bool = False,
    ) -> None:
        super().__init__(parent)
        self.inspection = inspection
        self.plan = inspection.sync_plan
        self.allow_delete = allow_delete
        self.result_action = "close"
        self.setWindowTitle(f"ZERF-Tag prüfen · {inspection.date}")
        self.resize(1080, 520)
        layout = QVBoxLayout(self)
        explanation = QLabel(
            "Der ZERF-Tag wurde ausschliesslich gelesen. Unter „In ZERF vorhanden“ "
            "stehen alle Serverbuchungen; der Helper-Abgleich ist davon getrennt."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        if not self.plan.write_contract_complete:
            self.format_warning_label = QLabel(
                "ZERF lieferte die Zeitformate nicht vollständig. Die Prüfung ist "
                "möglich, eine Übertragung bleibt aus Sicherheitsgründen gesperrt."
            )
            self.format_warning_label.setWordWrap(True)
            self.format_warning_label.setStyleSheet("color: #b45309;")
            layout.addWidget(self.format_warning_label)
        else:
            self.format_warning_label = None

        self.tabs = QTabWidget()
        self.remote_table = QTableWidget(len(inspection.remote_entries), 7)
        self.remote_table.setObjectName("ZerfRemoteEntriesTable")
        self.remote_table.setHorizontalHeaderLabels(
            [
                "Löschen",
                "Status",
                "Von–Bis",
                "Auftrag",
                "Kostenart",
                "Bemerkung",
                "Schutzstatus",
            ]
        )
        self.remote_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.remote_table.setSelectionBehavior(QTableWidget.SelectRows)
        for row, entry in enumerate(inspection.remote_entries):
            protected = (
                entry.locked
                or bool(entry.read_only_message.strip())
                or entry.status.strip().upper() not in self.OPEN_STATUSES
                or (allow_delete and not entry.delete_guards_complete)
            )
            protection = entry.read_only_message.strip()
            if not protection:
                protection = "gesperrt" if protected else "offen"
            if allow_delete and not entry.delete_guards_complete:
                protection = "Löschvorprüfung: Schutzfelder unvollständig"
            selection_item = QTableWidgetItem()
            selection_item.setTextAlignment(Qt.AlignCenter)
            selection_item.setCheckState(Qt.Unchecked)
            selection_item.setData(Qt.UserRole, entry.remote_id)
            if allow_delete and not protected:
                selection_item.setFlags(
                    Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable
                )
                selection_item.setToolTip("Eintrag zum Löschen auswählen")
            else:
                selection_item.setFlags(Qt.NoItemFlags)
                selection_item.setToolTip(
                    protection
                    if protected
                    else "Löschen ist nur über die separate Löschaktion möglich."
                )
            self.remote_table.setItem(row, 0, selection_item)
            values = [
                entry.status or "offen",
                f"{entry.start_time}–{entry.end_time}",
                entry.project_display,
                entry.cost_type_display,
                entry.comment or "—",
                protection,
            ]
            details = f"Recid: {entry.remote_id} · Revision: {entry.revision}"
            for column, value in enumerate(values, start=1):
                item = QTableWidgetItem(value)
                item.setToolTip(details)
                item.setData(Qt.UserRole, entry.remote_id)
                if protected:
                    item.setForeground(Qt.red)
                self.remote_table.setItem(row, column, item)
        self.remote_table.resizeColumnsToContents()
        self.remote_table.horizontalHeader().setStretchLastSection(True)
        self.tabs.addTab(
            self.remote_table,
            f"In ZERF vorhanden ({len(inspection.remote_entries)})",
        )

        plan = inspection.sync_plan
        self.comparison_table = QTableWidget(len(plan.actions), 6)
        self.comparison_table.setObjectName("HelperComparisonTable")
        self.comparison_table.setHorizontalHeaderLabels(
            ["Status", "Von–Bis", "Auftrag", "Kostenart", "Bemerkung", "Begründung"]
        )
        self.comparison_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.comparison_table.setSelectionBehavior(QTableWidget.SelectRows)
        for row, action in enumerate(plan.actions):
            desired = action.desired
            values = [
                action.display_state,
                f"{desired.start_time}–{desired.end_time}" if desired else "—",
                desired.project_number if desired else "—",
                desired.cost_type_code if desired else "—",
                desired.comment if desired else "—",
                action.reason,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if action.kind in {"conflict", "protected", "error"}:
                    item.setForeground(Qt.red)
                self.comparison_table.setItem(row, column, item)
        self.comparison_table.resizeColumnsToContents()
        self.comparison_table.horizontalHeader().setStretchLastSection(True)
        self.tabs.addTab(
            self.comparison_table, f"Abgleich mit dem Helper ({len(plan.actions)})"
        )
        self.table = self.comparison_table
        layout.addWidget(self.tabs)

        delete_controls = QHBoxLayout()
        self.select_all_deletable_button = QPushButton(
            "Alle löschbaren auswählen"
        )
        self.select_all_deletable_button.setEnabled(
            allow_delete and any(self._entry_is_deletable(entry) for entry in inspection.remote_entries)
        )
        self.select_all_deletable_button.clicked.connect(
            self._select_all_deletable
        )
        delete_controls.addWidget(self.select_all_deletable_button)
        delete_controls.addStretch()
        if allow_delete:
            layout.addLayout(delete_controls)

        counts = {kind: sum(action.kind == kind for action in plan.actions) for kind in {action.kind for action in plan.actions}}
        self.summary_label = QLabel(
            f"{counts.get('already_present', 0)} bereits vorhanden · "
            f"{counts.get('create', 0)} neu · {counts.get('update', 0)} Änderungen · "
            f"{counts.get('conflict', 0) + counts.get('protected', 0) + counts.get('error', 0)} Konflikte/Fehler"
        )
        layout.addWidget(self.summary_label)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.buttons.rejected.connect(self.reject)
        self.execute_button: QPushButton | None = None
        self.delete_button: QPushButton | None = None
        if allow_execute and plan.writable_actions and plan.write_contract_complete:
            self.execute_button = self.buttons.addButton(
                "Angezeigte Änderungen übertragen", QDialogButtonBox.AcceptRole
            )
            self.execute_button.clicked.connect(self._accept_execute)
        if allow_delete:
            self.delete_button = self.buttons.addButton(
                "0 ausgewählte Einträge löschen",
                QDialogButtonBox.DestructiveRole,
            )
            self.delete_button.setEnabled(False)
            self.delete_button.clicked.connect(self._accept_delete)
            self.remote_table.itemChanged.connect(self._remote_selection_changed)
        layout.addWidget(self.buttons)

    @classmethod
    def _entry_is_deletable(cls, entry: RemoteTimeEntry) -> bool:
        return not (
            not entry.delete_guards_complete
            or entry.locked
            or bool(entry.read_only_message.strip())
            or entry.status.strip().upper() not in cls.OPEN_STATUSES
        )

    def selected_remote_ids(self) -> set[int]:
        selected: set[int] = set()
        for row in range(self.remote_table.rowCount()):
            item = self.remote_table.item(row, 0)
            if item is not None and item.checkState() == Qt.Checked:
                selected.add(int(item.data(Qt.UserRole)))
        return selected

    def selected_remote_entries(self) -> tuple[RemoteTimeEntry, ...]:
        selected = self.selected_remote_ids()
        return tuple(
            entry
            for entry in self.inspection.remote_entries
            if entry.remote_id in selected
        )

    def _remote_selection_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0 or self.delete_button is None:
            return
        count = len(self.selected_remote_ids())
        self.delete_button.setText(f"{count} ausgewählte Einträge löschen")
        self.delete_button.setEnabled(count > 0)

    def _select_all_deletable(self) -> None:
        for row, entry in enumerate(self.inspection.remote_entries):
            if self._entry_is_deletable(entry):
                self.remote_table.item(row, 0).setCheckState(Qt.Checked)

    def _accept_execute(self) -> None:
        self.result_action = "execute"
        self.accept()

    def _accept_delete(self) -> None:
        if not self.selected_remote_ids():
            return
        self.result_action = "delete"
        self.accept()


class DeleteConfirmationDialog(QDialog):
    def __init__(
        self,
        day: str,
        entries: tuple[RemoteTimeEntry, ...],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("ZERF-Einträge endgültig löschen")
        self.resize(980, 420)
        layout = QVBoxLayout(self)

        warning = QLabel(
            f"Am {day} werden ausschließlich die folgenden {len(entries)} "
            "ZERF-Einträge gelöscht. Dieser Vorgang kann nicht rückgängig "
            "gemacht werden."
        )
        warning.setWordWrap(True)
        warning.setStyleSheet("color: #b91c1c; font-weight: 600;")
        layout.addWidget(warning)

        self.table = QTableWidget(len(entries), 6)
        self.table.setHorizontalHeaderLabels(
            ["Datum", "Von–Bis", "Auftrag", "Kostenart", "Bemerkung", "Recid"]
        )
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        for row, entry in enumerate(entries):
            values = (
                entry.date,
                f"{entry.start_time}–{entry.end_time}",
                entry.project_display,
                entry.cost_type_display,
                entry.comment or "—",
                str(entry.remote_id),
            )
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)

        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        confirm_button = buttons.addButton(
            f"{len(entries)} Einträge endgültig löschen",
            QDialogButtonBox.DestructiveRole,
        )
        confirm_button.clicked.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
