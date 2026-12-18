from __future__ import annotations

from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from app.integrations.messerli_web.models import RemoteTimeEntry
from app.services.day_replace_service import ReplacePreview

ROW_STYLES = {
    "keep": ("Bleibt", "#334155"),
    "update": ("Wird überschrieben", "#B45309"),
    "create": ("Wird angelegt", "#166534"),
    "delete": ("Wird gelöscht", "#B91C1C"),
    "locked": ("Bleibt (gesperrt)", "#64748B"),
    "conflict": ("Konflikt", "#B91C1C"),
}


def _display_date(day: str) -> str:
    try:
        return date.fromisoformat(day).strftime("%d.%m.%Y")
    except ValueError:
        return day


def _entry_summary(entry: RemoteTimeEntry) -> str:
    parts = [entry.project_display, entry.cost_type_display]
    if entry.comment:
        parts.append(entry.comment)
    return " · ".join(part for part in parts if part and part != "—")


class ReplaceConfirmationDialog(QDialog):
    """Zeigt, was «In Webapp überschreiben» für den Tag ändert, und fragt nach."""

    def __init__(self, preview: ReplacePreview, parent=None) -> None:
        super().__init__(parent)
        self.preview = preview
        self.setObjectName("ReplaceConfirmationDialog")
        self.setWindowTitle(f"In Webapp überschreiben · {_display_date(preview.date)}")
        self.resize(980, 500)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        intro = QLabel(
            f"ZERF wird am {_display_date(preview.date)} genau an den Messerli Helper "
            "angeglichen. Im Helper wird nichts verändert. Vor dem Schreiben wird der "
            "ZERF-Tag als Sicherung gespeichert."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        rows = self._build_rows()
        self.table = QTableWidget(len(rows), 6)
        self.table.setObjectName("ReplacePlanTable")
        self.table.setHorizontalHeaderLabels(
            ["Aktion", "Von–Bis", "Auftrag", "Kostenart", "Bemerkung", "Hinweis"]
        )
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.verticalHeader().setVisible(False)
        for row, (kind, values) in enumerate(rows):
            label, color = ROW_STYLES[kind]
            for column, value in enumerate([label, *values]):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setForeground(QColor(color))
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                elif kind in {"delete", "locked"}:
                    item.setForeground(QColor(color))
                self.table.setItem(row, column, item)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, stretch=1)

        counts = {kind: sum(1 for item_kind, _ in rows if item_kind == kind) for kind in ROW_STYLES}
        self.summary_label = QLabel(
            f"{counts['delete']} löschen · {counts['update']} überschreiben · "
            f"{counts['create']} anlegen · {counts['keep']} bleiben"
            + (f" · {counts['locked']} gesperrt" if counts["locked"] else "")
        )
        self.summary_label.setObjectName("ReplaceSummaryLabel")
        layout.addWidget(self.summary_label)

        self.notice_label = QLabel(self._notice_text())
        self.notice_label.setObjectName("ReplaceNoticeLabel")
        self.notice_label.setWordWrap(True)
        self.notice_label.setVisible(bool(self.notice_label.text()))
        self.notice_label.setStyleSheet(
            "color: #B91C1C; font-weight: 600;"
            if preview.blocking_actions
            or not preview.plan.write_contract_complete
            or any(action.kind == "conflict" for action in preview.expense_actions)
            else "color: #334155;"
        )
        layout.addWidget(self.notice_label)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Cancel).setText("Abbrechen")
        self.confirm_button: QPushButton = self.buttons.addButton(
            "In Webapp überschreiben", QDialogButtonBox.AcceptRole
        )
        self.confirm_button.setObjectName("ReplaceConfirmButton")
        self.confirm_button.setEnabled(preview.can_execute)
        self.confirm_button.clicked.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

    def _notice_text(self) -> str:
        text = self._time_notice_text()
        conflicts = [a.reason for a in self.preview.expense_actions if a.kind == "conflict"]
        if conflicts:
            note = "Mittagsspesen werden nicht übertragen: " + " ".join(conflicts)
            text = f"{text}\n{note}" if text else note
        return text

    def _time_notice_text(self) -> str:
        preview = self.preview
        if preview.blocking_actions:
            reasons = "\n".join(
                f"• {action.desired.start_time if action.desired else ''}–"
                f"{action.desired.end_time if action.desired else ''}: {action.reason}"
                for action in preview.blocking_actions
            )
            return (
                "Überschreiben ist nicht möglich, solange diese Punkte offen sind. "
                "Bitte im Helper korrigieren:\n" + reasons
            )
        if preview.plan.writable_actions and not preview.plan.write_contract_complete:
            return (
                "ZERF lieferte die Zeitformate nicht vollständig; aus Sicherheitsgründen "
                "wird nichts geschrieben."
            )
        if not preview.has_changes:
            return "ZERF entspricht diesem Tag bereits. Es gibt nichts zu überschreiben."
        if preview.deletes:
            count = len(preview.deletes)
            subject = "1 ZERF-Eintrag wird" if count == 1 else f"{count} ZERF-Einträge werden"
            return f"{subject} gelöscht. Das lässt sich in ZERF nicht rückgängig machen."
        return ""

    def _build_rows(self) -> list[tuple[str, list[str]]]:
        preview = self.preview
        remote_by_id = {entry.remote_id: entry for entry in preview.inspection.remote_entries}
        rows: list[tuple[str, str, list[str]]] = []
        for action in preview.plan.actions:
            desired = action.desired
            if desired is None:
                continue
            if action.kind == "already_present":
                kind = "keep"
            elif action.kind in {"create", "update"}:
                kind = action.kind
            else:
                kind = "conflict"
            hint = ""
            if action.kind == "update" and action.remote_id in remote_by_id:
                hint = "vorher: " + _entry_summary(remote_by_id[action.remote_id])
            elif kind == "conflict":
                hint = action.reason
            rows.append(
                (
                    desired.start_time,
                    kind,
                    [
                        f"{desired.start_time}–{desired.end_time}",
                        desired.project_number or "—",
                        desired.cost_type_code or "—",
                        desired.comment or "—",
                        hint,
                    ],
                )
            )
        for kind, entries in (("delete", preview.deletes), ("locked", preview.kept_protected)):
            for entry in entries:
                rows.append(
                    (
                        entry.start_time,
                        kind,
                        [
                            f"{entry.start_time}–{entry.end_time}",
                            entry.project_display,
                            entry.cost_type_display,
                            entry.comment or "—",
                            entry.read_only_message.strip()
                            if kind == "locked"
                            else "nicht im Helper",
                        ],
                    )
                )
        rows.sort(key=lambda item: item[0])
        result = [(kind, values) for _start, kind, values in rows]
        # Mittagsspesen (eigener ZERF-Bereich) am Schluss.
        for action in preview.expense_actions:
            desired, remote = action.desired, action.remote
            project = (
                desired.project_number if desired else remote.project_display if remote else "—"
            )
            cost = (
                desired.cost_type_name if desired else remote.cost_type_name if remote else "52"
            )
            amount = desired.amount if desired else remote.amount if remote else None
            hint = action.reason
            if amount is not None:
                hint = f"{amount:.2f} Fr. · {hint}"
            result.append((action.kind, ["Spese", project or "—", cost or "52", "Mittag", hint]))
        return result
