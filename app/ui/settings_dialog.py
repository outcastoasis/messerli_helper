from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.changelog import changelog_html
from app.metadata import APP_GITHUB_REPOSITORY_SLUG, APP_NAME, APP_PUBLISHER
from app.models.preferences import AppPreferences
from app.services.credential_service import CredentialService
from app.ui.assistant_workers import CalendarLoadWorker
from app.ui.connection_dialog import ConnectionSettingsWidget
from app.ui.template_manager_dialog import _favorite_checkbox_style
from app.ui.template_panel import create_busy_bar

PAGE_ABOUT = "About"
PAGE_WEBAPP = "Webapp-ZERF"
PAGE_VIEW = "Ansicht"
PAGE_CALENDAR = "Kalender"
PAGES = (PAGE_ABOUT, PAGE_WEBAPP, PAGE_VIEW, PAGE_CALENDAR)


def _title(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet("font-weight: 700; font-size: 16px;")
    return label


def _hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet("color: #475569;")
    return label


def _checkbox(text: str, checked: bool) -> QCheckBox:
    box = QCheckBox(text)
    box.setChecked(checked)
    box.setStyleSheet(_favorite_checkbox_style())
    return box


class SettingsDialog(QDialog):
    """Einstellungen (Zahnrad): About, Webapp-ZERF, Ansicht, Kalender."""

    def __init__(
        self,
        preferences: AppPreferences,
        credential_service: CredentialService,
        data_dir: Path,
        parent=None,
        *,
        start_page: str = PAGE_ABOUT,
    ) -> None:
        super().__init__(parent)
        self.preferences = preferences
        self.data_dir = Path(data_dir)
        self.calendar_worker: CalendarLoadWorker | None = None
        self.setObjectName("SettingsDialog")
        self.setWindowTitle("Einstellungen")
        self.resize(820, 560)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 12)
        body = QHBoxLayout()
        body.setSpacing(14)
        self.navigation = QListWidget()
        self.navigation.setObjectName("SettingsNavigation")
        self.navigation.setFixedWidth(170)
        self.navigation.setSpacing(2)
        self.navigation.addItems(list(PAGES))
        self.navigation.setStyleSheet(
            "QListWidget#SettingsNavigation::item { padding: 8px 10px; border-radius: 8px; }"
            "QListWidget#SettingsNavigation::item:selected { background: #DBEAFE; color: #0F172A; }"
        )
        self.pages = QStackedWidget()
        self.connection_settings = ConnectionSettingsWidget(preferences, credential_service, self)
        for widget in (
            self._build_about_page(),
            self._wrap(PAGE_WEBAPP, "Verbindung zur ZERF-Webapp für «Lokale Einträge übertragen», "
                       "«In Webapp überschreiben» und die Projektsuche.", self.connection_settings),
            self._build_view_page(),
            self._build_calendar_page(),
        ):
            self.pages.addWidget(widget)
        self.navigation.currentRowChanged.connect(self.pages.setCurrentIndex)
        body.addWidget(self.navigation)
        body.addWidget(self.pages, stretch=1)
        layout.addLayout(body, stretch=1)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Save).setText("Speichern")
        self.buttons.button(QDialogButtonBox.Cancel).setText("Abbrechen")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.connection_settings.busy_changed.connect(
            lambda busy: self.buttons.setEnabled(not busy)
        )
        layout.addWidget(self.buttons)
        self.show_page(start_page)

    @property
    def last_connection_status(self):
        return self.connection_settings.last_status

    def show_page(self, name: str) -> None:
        index = PAGES.index(name) if name in PAGES else 0
        self.navigation.setCurrentRow(index)

    @staticmethod
    def _wrap(title: str, hint: str, content: QWidget) -> QWidget:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(10)
        page_layout.addWidget(_title(title))
        page_layout.addWidget(_hint(hint))
        page_layout.addWidget(content)
        page_layout.addStretch()
        return page

    # ------------------------------------------------------------------ About
    def _build_about_page(self) -> QWidget:
        content = QWidget()
        form = QFormLayout(content)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(10)
        form.addRow("Version", QLabel(__version__))
        form.addRow("Herausgeber", QLabel(APP_PUBLISHER))
        form.addRow("Projekt", QLabel(f"github.com/{APP_GITHUB_REPOSITORY_SLUG}"))
        data_label = QLabel(str(self.data_dir))
        data_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        data_label.setWordWrap(True)
        open_button = QPushButton("Datenordner öffnen")
        open_button.clicked.connect(self._open_data_dir)
        data_row = QVBoxLayout()
        data_row.setSpacing(6)
        data_row.addWidget(data_label)
        data_row.addWidget(open_button, alignment=Qt.AlignLeft)
        form.addRow("Datenordner", data_row)
        form.addRow(
            "Inhalt",
            _hint(
                "Einträge (days), Projektvorlagen (templates.json), Einstellungen, "
                "Protokolle (logs) und Sicherungen vor dem Überschreiben in ZERF "
                "(zerf-sicherungen)."
            ),
        )
        form.addRow("Symbole", QLabel("Lucide (ISC-Lizenz)"))

        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(10)
        page_layout.addWidget(_title(APP_NAME))
        page_layout.addWidget(
            _hint("Hilfe für die Erfassung im Messerli Zeiterfassungs-System.")
        )
        page_layout.addWidget(content)
        changelog_title = QLabel("Änderungsverlauf")
        changelog_title.setStyleSheet("font-weight: 700; margin-top: 6px;")
        page_layout.addWidget(changelog_title)
        self.changelog_view = QTextBrowser()
        self.changelog_view.setObjectName("ChangelogView")
        self.changelog_view.setOpenExternalLinks(False)
        self.changelog_view.setHtml(changelog_html())
        self.changelog_view.setStyleSheet(
            "QTextBrowser#ChangelogView { background: #FFFFFF; border: 1px solid #CBD5E1;"
            " border-radius: 8px; padding: 6px; }"
        )
        page_layout.addWidget(self.changelog_view, stretch=1)
        return page

    def _open_data_dir(self) -> None:
        try:
            os.startfile(str(self.data_dir))  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass

    # ----------------------------------------------------------------- Ansicht
    def _build_view_page(self) -> QWidget:
        content = QWidget()
        box = QVBoxLayout(content)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(12)
        self.show_pc_markers_checkbox = _checkbox(
            "PC-Ein- und Ausschaltzeiten in der Tagesplanung anzeigen",
            self.preferences.show_pc_markers,
        )
        self.show_calendar_button_checkbox = _checkbox(
            "Button «Kalendereinträge anlegen» anzeigen",
            self.preferences.show_calendar_button,
        )
        self.show_web_tile_checkbox = _checkbox(
            "Kachel «Messerli Web» anzeigen", self.preferences.show_web_tile
        )
        box.addWidget(self.show_pc_markers_checkbox)
        box.addWidget(
            _hint(
                "Liest Anmeldung, Aufwachen, Abmeldung und Energiesparmodus aus dem "
                "Windows-Ereignisprotokoll. Ausgeblendet werden die Zeiten nicht geladen."
            )
        )
        box.addWidget(self.show_calendar_button_checkbox)
        box.addWidget(self.show_web_tile_checkbox)
        return self._wrap(PAGE_VIEW, "Was im Hauptfenster angezeigt wird.", content)

    # ---------------------------------------------------------------- Kalender
    def _build_calendar_page(self) -> QWidget:
        content = QWidget()
        box = QVBoxLayout(content)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        form = QFormLayout()
        self.mailbox_combo = QComboBox()
        self.mailbox_combo.setObjectName("CalendarMailboxCombo")
        self.mailbox_combo.setEditable(True)
        self.mailbox_combo.addItem("")
        if self.preferences.calendar_mailbox:
            self.mailbox_combo.addItem(self.preferences.calendar_mailbox)
        self.mailbox_combo.setCurrentText(self.preferences.calendar_mailbox)
        self.mailbox_combo.lineEdit().setPlaceholderText("Standardkalender von Outlook")
        form.addRow("Postfach", self.mailbox_combo)
        box.addLayout(form)

        test_row = QHBoxLayout()
        self.calendar_test_button = QPushButton("Kalender prüfen")
        self.calendar_test_button.setObjectName("CalendarTestButton")
        self.calendar_test_button.clicked.connect(self._test_calendar)
        test_row.addWidget(self.calendar_test_button)
        test_row.addStretch()
        box.addLayout(test_row)
        self.calendar_progress_bar = create_busy_bar("CalendarProgressBar")
        box.addWidget(self.calendar_progress_bar)
        self.calendar_status_label = QLabel(
            "Liest heutige Termine und zeigt die verfügbaren Postfächer an."
        )
        self.calendar_status_label.setObjectName("CalendarStatusLabel")
        self.calendar_status_label.setWordWrap(True)
        box.addWidget(self.calendar_status_label)

        self.include_all_day_checkbox = _checkbox(
            "Ganztägige Termine in der Auswahl anzeigen (nicht vorausgewählt)",
            self.preferences.calendar_include_all_day,
        )
        self.include_free_checkbox = _checkbox(
            "Als «frei» markierte Termine vorauswählen",
            self.preferences.calendar_include_free,
        )
        self.hide_private_checkbox = _checkbox(
            "Titel privater Termine ausblenden (als «Privat» übernehmen)",
            self.preferences.calendar_hide_private_titles,
        )
        for widget in (
            self.include_all_day_checkbox,
            self.include_free_checkbox,
            self.hide_private_checkbox,
        ):
            box.addWidget(widget)
        box.addWidget(
            _hint(
                "Regeln: Beginn wird auf die Viertelstunde abgerundet, Ende aufgerundet. "
                "Abgesagte, abgelehnte und Termine über 4 Std. werden angezeigt, aber "
                "nicht vorausgewählt. Gelesen werden nur Betreff und Zeiten. Benötigt "
                "das klassische Outlook (das neue Outlook hat keine lokale Schnittstelle)."
            )
        )
        return self._wrap(
            PAGE_CALENDAR,
            "Quelle und Regeln für «Kalendereinträge anlegen».",
            content,
        )

    def _test_calendar(self) -> None:
        if self.calendar_worker is not None:
            return
        self.calendar_test_button.setEnabled(False)
        self.calendar_progress_bar.setVisible(True)
        self.calendar_status_label.setStyleSheet("")
        self.calendar_status_label.setText("Outlook wird abgefragt …")
        worker = CalendarLoadWorker(
            date.today().isoformat(), self.mailbox_combo.currentText().strip(), self
        )
        self.calendar_worker = worker
        worker.completed.connect(self._calendar_test_completed)
        worker.failed.connect(self._calendar_test_failed)
        worker.finished.connect(self._calendar_worker_finished)
        worker.start()

    def _calendar_test_completed(self, result) -> None:
        current = self.mailbox_combo.currentText()
        known = {self.mailbox_combo.itemText(i) for i in range(self.mailbox_combo.count())}
        for mailbox in getattr(result, "mailboxes", ()):
            if mailbox not in known:
                self.mailbox_combo.addItem(mailbox)
        self.mailbox_combo.setCurrentText(current)
        count = len(getattr(result, "appointments", ()))
        self.calendar_status_label.setStyleSheet("color: #166534;")
        self.calendar_status_label.setText(
            f"✓ Outlook erreichbar · Postfach: {result.mailbox or 'Standard'} · "
            f"heute {count} Termin{'e' if count != 1 else ''}"
        )

    def _calendar_test_failed(self, message: str) -> None:
        self.calendar_status_label.setStyleSheet("color: #B91C1C;")
        self.calendar_status_label.setText(f"✗ Kalender nicht erreichbar\n{message}")

    def _calendar_worker_finished(self) -> None:
        worker = self.calendar_worker
        self.calendar_worker = None
        if worker is not None:
            worker.deleteLater()
        self.calendar_test_button.setEnabled(True)
        self.calendar_progress_bar.setVisible(False)

    # --------------------------------------------------------------- Speichern
    def accept(self) -> None:
        if not self.connection_settings.validate():
            self.show_page(PAGE_WEBAPP)
            return
        self.connection_settings.apply()
        prefs = self.preferences
        prefs.show_pc_markers = self.show_pc_markers_checkbox.isChecked()
        prefs.show_calendar_button = self.show_calendar_button_checkbox.isChecked()
        prefs.show_web_tile = self.show_web_tile_checkbox.isChecked()
        prefs.calendar_mailbox = self.mailbox_combo.currentText().strip()
        prefs.calendar_include_all_day = self.include_all_day_checkbox.isChecked()
        prefs.calendar_include_free = self.include_free_checkbox.isChecked()
        prefs.calendar_hide_private_titles = self.hide_private_checkbox.isChecked()
        super().accept()

    def done(self, result: int) -> None:
        for worker in (self.calendar_worker, self.connection_settings.worker):
            if worker is not None and worker.isRunning():
                worker.wait(5000)
        super().done(result)
