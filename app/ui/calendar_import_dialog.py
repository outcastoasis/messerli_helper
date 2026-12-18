from __future__ import annotations

from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from app.services.calendar_service import CalendarCandidate


class CalendarImportDialog(QDialog):
    """Auswahl, welche Outlook-Termine als Blöcke angelegt werden."""

    def __init__(
        self, day: str, mailbox: str, candidates: list[CalendarCandidate], parent=None
    ) -> None:
        super().__init__(parent)
        self.candidates = candidates
        try:
            day_text = date.fromisoformat(day).strftime("%d.%m.%Y")
        except ValueError:
            day_text = day
        self.setObjectName("CalendarImportDialog")
        self.setWindowTitle(f"Kalendereinträge anlegen · {day_text}")
        self.resize(860, 440)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        intro = QLabel(
            f"Termine aus Outlook{f' ({mailbox})' if mailbox else ''}. Ausgewählte "
            "Termine werden als Einträge ohne Projekt angelegt; der Titel wird zur "
            "Bemerkung. Danach jeden Eintrag anklicken und ein Projekt zuweisen."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.table = QTableWidget(len(candidates), 3)
        self.table.setObjectName("CalendarCandidatesTable")
        self.table.setHorizontalHeaderLabels(["Zeit (gerundet)", "Titel", "Hinweis"])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        for row, candidate in enumerate(candidates):
            time_item = QTableWidgetItem(f"{candidate.start_time}–{candidate.end_time}")
            if candidate.selectable:
                time_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                time_item.setCheckState(Qt.Checked if candidate.selected else Qt.Unchecked)
            else:
                time_item.setFlags(Qt.NoItemFlags)
            self.table.setItem(row, 0, time_item)
            title_item = QTableWidgetItem(candidate.title)
            note_item = QTableWidgetItem(candidate.note_text)
            if not candidate.selectable or not candidate.selected:
                for item in (title_item, note_item):
                    item.setForeground(QColor("#64748B"))
            self.table.setItem(row, 1, title_item)
            self.table.setItem(row, 2, note_item)
        self.table.itemChanged.connect(lambda _item: self._update_button())
        layout.addWidget(self.table, stretch=1)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Cancel).setText("Abbrechen")
        self.create_button: QPushButton = self.buttons.addButton(
            "Ausgewählte anlegen", QDialogButtonBox.AcceptRole
        )
        self.create_button.setObjectName("PrimaryButton")
        self.create_button.clicked.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self._update_button()

    def selected_candidates(self) -> list[CalendarCandidate]:
        selected = []
        for row, candidate in enumerate(self.candidates):
            item = self.table.item(row, 0)
            if candidate.selectable and item is not None and item.checkState() == Qt.Checked:
                selected.append(candidate)
        return selected

    def _update_button(self) -> None:
        count = len(self.selected_candidates())
        self.create_button.setEnabled(count > 0)
        self.create_button.setText(
            "Ausgewählte anlegen" if count != 1 else "1 Termin anlegen"
        )
        if count > 1:
            self.create_button.setText(f"{count} Termine anlegen")
