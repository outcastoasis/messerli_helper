from __future__ import annotations

from app.metadata import APP_NAME

try:
    import keyring
    from keyring.errors import KeyringError
except ImportError:  # pragma: no cover - surfaced as a friendly runtime error
    keyring = None

    class KeyringError(Exception):
        pass


class CredentialService:
    """Persist ZERF passwords exclusively in the operating-system vault."""

    SERVICE_NAME = f"{APP_NAME} / ZERF Web"

    def get_password(self, username: str) -> str | None:
        if keyring is None:
            raise RuntimeError("Windows Credential Manager ist nicht verfügbar.")
        if not username.strip():
            return None
        try:
            return keyring.get_password(self.SERVICE_NAME, username.strip())
        except KeyringError as exc:
            raise RuntimeError("Passwort konnte nicht aus dem Windows Credential Manager gelesen werden.") from exc

    def set_password(self, username: str, password: str) -> None:
        if keyring is None:
            raise RuntimeError("Windows Credential Manager ist nicht verfügbar.")
        if not username.strip() or not password:
            raise ValueError("Benutzername und Passwort werden benötigt.")
        try:
            keyring.set_password(self.SERVICE_NAME, username.strip(), password)
        except KeyringError as exc:
            raise RuntimeError("Passwort konnte nicht im Windows Credential Manager gespeichert werden.") from exc

    def delete_password(self, username: str) -> None:
        if keyring is None or not username.strip():
            return
        try:
            keyring.delete_password(self.SERVICE_NAME, username.strip())
        except keyring.errors.PasswordDeleteError:
            return
        except KeyringError as exc:
            raise RuntimeError("Passwort konnte nicht aus dem Windows Credential Manager entfernt werden.") from exc
