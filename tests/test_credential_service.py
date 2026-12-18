from app.services import credential_service as module


class MemoryKeyring:
    class errors:
        class PasswordDeleteError(Exception):
            pass

    def __init__(self) -> None:
        self.values = {}

    def set_password(self, service, username, password):
        self.values[(service, username)] = password

    def get_password(self, service, username):
        return self.values.get((service, username))

    def delete_password(self, service, username):
        try:
            del self.values[(service, username)]
        except KeyError as exc:
            raise self.errors.PasswordDeleteError from exc


def test_password_roundtrip_uses_credential_backend_only(monkeypatch) -> None:
    backend = MemoryKeyring()
    monkeypatch.setattr(module, "keyring", backend)
    service = module.CredentialService()
    service.set_password("tester", "secret")
    assert service.get_password("tester") == "secret"
    service.delete_password("tester")
    assert service.get_password("tester") is None
