from __future__ import annotations

from datetime import date

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from app.constants import (
    CERTIFICATE_MODE_AUTOMATIC,
    CERTIFICATE_MODE_PINNED,
    CERTIFICATE_MODE_STRICT,
    TRANSFER_MODE_KEYBOARD,
    TRANSFER_MODE_WEBAPI,
)
from app.integrations.messerli_web.client import MesserliWebConfig
from app.models.preferences import AppPreferences
from app.services.credential_service import CredentialService
from app.ui.sync_workers import ConnectionTestWorker


class ConnectionDialog(QDialog):
    def __init__(
        self,
        preferences: AppPreferences,
        credential_service: CredentialService,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.preferences = preferences
        self.credential_service = credential_service
        self.worker: ConnectionTestWorker | None = None
        self.last_status = None
        self.setWindowTitle("Messerli Web konfigurieren")
        self.setMinimumWidth(560)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.base_url_edit = QLineEdit(preferences.web_base_url)
        self.base_url_edit.setObjectName("WebBaseUrlEdit")
        self.base_url_edit.setPlaceholderText("z.B. https://zerf.firma.ch")
        self.base_url_edit.setToolTip(
            "HTTPS-Adresse der ZERF-Webapp ohne Pfad, z.B. https://zerf.firma.ch"
        )
        self.username_edit = QLineEdit(preferences.web_username)
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setPlaceholderText("Aus Windows Credential Manager verwenden")
        self.transfer_combo = QComboBox()
        self.transfer_combo.addItem("Tastatur (Fallback)", TRANSFER_MODE_KEYBOARD)
        self.transfer_combo.addItem("Messerli WebAPI", TRANSFER_MODE_WEBAPI)
        self.transfer_combo.setCurrentIndex(
            max(0, self.transfer_combo.findData(preferences.transfer_mode))
        )
        self.certificate_combo = QComboBox()
        self.certificate_combo.addItem("Automatisch", CERTIFICATE_MODE_AUTOMATIC)
        self.certificate_combo.addItem("Strikt", CERTIFICATE_MODE_STRICT)
        self.certificate_combo.addItem("Gepinntes Zertifikat", CERTIFICATE_MODE_PINNED)
        self.certificate_combo.setCurrentIndex(
            max(0, self.certificate_combo.findData(preferences.certificate_mode))
        )
        self.fingerprint_edit = QLineEdit(preferences.certificate_fingerprint)
        self.fingerprint_edit.setObjectName("CertificateFingerprintEdit")
        self.fingerprint_edit.setPlaceholderText(
            "Optional – nur nötig bei eigenem Firmenzertifikat"
        )
        self.fingerprint_edit.setToolTip(
            "SHA-256-Fingerabdruck des Server-Zertifikats dieser Webadresse. "
            "Wird nur verwendet, wenn die normale Zertifikatsprüfung scheitert "
            "(Modus „Automatisch“) oder der Modus „Gepinntes Zertifikat“ gewählt ist."
        )
        form.addRow("Webadresse", self.base_url_edit)
        form.addRow("Benutzername", self.username_edit)
        form.addRow("Passwort", self.password_edit)
        form.addRow("Übertragungsart", self.transfer_combo)
        form.addRow("Zertifikatsmodus", self.certificate_combo)
        form.addRow("SHA-256-Fingerabdruck", self.fingerprint_edit)
        layout.addLayout(form)

        actions = QHBoxLayout()
        self.store_password_button = QPushButton("Passwort sicher speichern/ändern")
        self.store_password_button.clicked.connect(self._store_password)
        self.test_button = QPushButton("Verbindung testen")
        self.test_button.clicked.connect(self._test_connection)
        actions.addWidget(self.store_password_button)
        actions.addStretch()
        actions.addWidget(self.test_button)
        layout.addLayout(actions)

        self.status_label = QLabel("Noch nicht getestet")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.button_box = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        self.button_box.button(QDialogButtonBox.Save).setText("Speichern")
        self.button_box.button(QDialogButtonBox.Cancel).setText("Abbrechen")
        self.button_box.accepted.connect(self.accept)
        self.button_box.rejected.connect(self.reject)
        layout.addWidget(self.button_box)

    def _config(self) -> MesserliWebConfig:
        return MesserliWebConfig(
            self.base_url_edit.text().strip().rstrip("/"),
            self.certificate_combo.currentData(),
            self._fingerprint(),
        )

    def _fingerprint(self) -> str:
        return "".join(self.fingerprint_edit.text().split()).replace(":", "").upper()

    def _password(self) -> str:
        password = self.password_edit.text()
        if password:
            return password
        return self.credential_service.get_password(self.username_edit.text().strip()) or ""

    def _store_password(self) -> None:
        try:
            self.credential_service.set_password(
                self.username_edit.text().strip(), self.password_edit.text()
            )
        except (RuntimeError, ValueError) as exc:
            QMessageBox.warning(self, "Passwort", str(exc))
            return
        self.password_edit.clear()
        self.status_label.setText("Passwort im Windows Credential Manager gespeichert.")

    def _test_connection(self) -> None:
        try:
            config = self._config()
            username = self.username_edit.text().strip()
            password = self._password()
            if not username or not password:
                raise ValueError("Benutzername und ein sicher gespeichertes Passwort werden benötigt.")
        except (RuntimeError, ValueError) as exc:
            QMessageBox.warning(self, "Messerli Web", str(exc))
            return
        self._set_busy(True)
        self.status_label.setText("Verbindung, Zertifikat und Anmeldung werden geprüft …")
        self.worker = ConnectionTestWorker(
            config, username, password, date.today().isoformat(), self
        )
        self.worker.completed.connect(self._test_completed)
        self.worker.failed.connect(self._test_failed)
        self.worker.finished.connect(self._worker_finished)
        self.worker.start()

    def _test_completed(self, status) -> None:
        self.last_status = status
        mode = {
            CERTIFICATE_MODE_STRICT: "strikt geprüft",
            CERTIFICATE_MODE_PINNED: "Fingerabdruck exakt geprüft",
        }.get(status.certificate_mode, status.certificate_mode)
        self.status_label.setText(
            f"✓ Verbindung erfolgreich · Zertifikat: {mode} · Anmeldung: {status.username}"
        )

    def _test_failed(self, message: str) -> None:
        self.status_label.setText(f"✗ {message}")

    def _worker_finished(self) -> None:
        if self.worker is not None:
            self.worker.deleteLater()
        self.worker = None
        self._set_busy(False)

    def _set_busy(self, busy: bool) -> None:
        self.test_button.setEnabled(not busy)
        self.store_password_button.setEnabled(not busy)
        self.button_box.setEnabled(not busy)

    def accept(self) -> None:
        try:
            self._config()
        except (RuntimeError, ValueError) as exc:
            QMessageBox.warning(self, "Messerli Web", str(exc))
            return
        self.preferences.web_base_url = self.base_url_edit.text().strip().rstrip("/")
        self.preferences.web_username = self.username_edit.text().strip()
        self.preferences.transfer_mode = self.transfer_combo.currentData()
        self.preferences.certificate_mode = self.certificate_combo.currentData()
        self.preferences.certificate_fingerprint = self._fingerprint()
        super().accept()
