from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from app.models.sync import DayInspectionResult


class SyncPreviewDialog(QDialog):
    """Vorschau für «Lokale Einträge übertragen» (ZERF wird nur ergänzt)."""

    OPEN_STATUSES = {"", "STATUS_OFFEN", "OFFEN", "OPEN"}

    def __init__(
        self,
        inspection: DayInspectionResult,
        allow_execute: bool,
        parent=None,
        *,
        expense_actions: tuple = (),
    ) -> None:
        super().__init__(parent)
        self.inspection = inspection
        self.plan = inspection.sync_plan
        self.expense_actions = tuple(expense_actions)
        self.result_action = "close"
        self.setWindowTitle(f"Lokale Einträge übertragen · {inspection.date}")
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
        self.remote_table = QTableWidget(len(inspection.remote_entries), 6)
        self.remote_table.setObjectName("ZerfRemoteEntriesTable")
        self.remote_table.setHorizontalHeaderLabels(
            ["Status", "Von–Bis", "Auftrag", "Kostenart", "Bemerkung", "Schutzstatus"]
        )
        self.remote_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.remote_table.setSelectionBehavior(QTableWidget.SelectRows)
        for row, entry in enumerate(inspection.remote_entries):
            protected = (
                entry.locked
                or bool(entry.read_only_message.strip())
                or entry.status.strip().upper() not in self.OPEN_STATUSES
            )
            protection = entry.read_only_message.strip() or (
                "gesperrt" if protected else "offen"
            )
            values = [
                entry.status or "offen",
                f"{entry.start_time}–{entry.end_time}",
                entry.project_display,
                entry.cost_type_display,
                entry.comment or "—",
                protection,
            ]
            details = f"Recid: {entry.remote_id} · Revision: {entry.revision}"
            for column, value in enumerate(values):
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

        counts = {
            kind: sum(action.kind == kind for action in plan.actions)
            for kind in {action.kind for action in plan.actions}
        }
        self.summary_label = QLabel(
            f"{counts.get('already_present', 0)} bereits vorhanden · "
            f"{counts.get('create', 0)} neu · {counts.get('update', 0)} Änderungen · "
            f"{counts.get('conflict', 0) + counts.get('protected', 0) + counts.get('error', 0)} Konflikte/Fehler"
        )
        layout.addWidget(self.summary_label)

        self.expense_label = QLabel(self._expense_text())
        self.expense_label.setObjectName("ExpensePreviewLabel")
        self.expense_label.setWordWrap(True)
        self.expense_label.setVisible(bool(self.expense_actions))
        if any(action.kind == "conflict" for action in self.expense_actions):
            self.expense_label.setStyleSheet("color: #B91C1C;")
        layout.addWidget(self.expense_label)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.buttons.rejected.connect(self.reject)
        self.execute_button: QPushButton | None = None
        expense_changes = any(action.is_change for action in self.expense_actions)
        if allow_execute and (
            (plan.writable_actions and plan.write_contract_complete)
            or (expense_changes and not plan.writable_actions)
        ):
            self.execute_button = self.buttons.addButton(
                "Angezeigte Änderungen übertragen", QDialogButtonBox.AcceptRole
            )
            self.execute_button.clicked.connect(self._accept_execute)
        layout.addWidget(self.buttons)

    def _expense_text(self) -> str:
        labels = {
            "create": "wird angelegt",
            "keep": "bereits vorhanden",
            "update": "wird überschrieben",
            "delete": "wird gelöscht",
            "locked": "gesperrt, bleibt",
        }
        lines = []
        for action in self.expense_actions:
            if action.kind == "conflict":
                lines.append(f"Mittagsspesen: {action.reason}")
            else:
                lines.append(f"{action.summary()} – {labels.get(action.kind, action.kind)}")
        return "\n".join(lines)

    def _accept_execute(self) -> None:
        self.result_action = "execute"
        self.accept()
