import pytest
import requests

from app.constants import CERTIFICATE_MODE_STRICT
from app.integrations.messerli_web.auth import authenticate
from app.integrations.messerli_web.client import MesserliWebConfig, MesserliWebGateway
from app.integrations.messerli_web.errors import (
    AuthenticationError,
    MesserliWebError,
    RemoteBusinessError,
    describe_connection_error,
    describe_http_status,
)


def _response(status: int, text: str = "", content_type: str = "text/html") -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = text.encode("utf-8")
    response.headers["Content-Type"] = content_type
    response.url = "https://zerf.example.test/Account/Login"
    return response


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (500, "HTTP 500 – Interner Fehler der Webapp. Möglicherweise sind alle Lizenzen besetzt."),
        (400, "HTTP 400 – Die Webapp ist aktuell nicht erreichbar"),
        (503, "Lizenzen besetzt"),
        (404, "Webadresse prüfen"),
        (418, "HTTP 418 – Die Webapp hat die Anfrage abgelehnt."),
    ],
)
def test_http_status_messages_name_possible_causes(status, expected) -> None:
    assert expected in describe_http_status(status)


def test_license_text_in_body_is_recognized() -> None:
    message = describe_http_status(500, "<h1>Keine freie Lizenz verfügbar</h1>")
    assert "Alle ZERF-Lizenzen sind besetzt" in message


def test_connection_errors_are_explained() -> None:
    assert "nicht erreichbar" in describe_connection_error(requests.exceptions.ConnectionError())
    assert "Zeitüberschreitung" in describe_connection_error(requests.exceptions.ReadTimeout())


class _Client:
    anti_forgery_token = ""

    def __init__(self, outcomes) -> None:
        self.outcomes = list(outcomes)

    def request(self, method, path, **kwargs):
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def test_login_page_http_500_reports_license_hint() -> None:
    with pytest.raises(AuthenticationError, match="Lizenzen"):
        authenticate(_Client([_response(500)]), "tester", "secret")


def test_unreachable_webapp_during_login_is_explained() -> None:
    with pytest.raises(RemoteBusinessError, match="nicht erreichbar"):
        authenticate(
            _Client([requests.exceptions.ConnectionError("refused")]), "tester", "secret"
        )


def test_json_request_http_error_uses_cause_text() -> None:
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT)
    )
    failing = _response(503)
    failing.url = "https://zerf.example.test/Zeit/Zeit/GetDayListSet"
    gateway.request = lambda *args, **kwargs: failing
    with pytest.raises(MesserliWebError, match="HTTP 503 – Die Webapp ist vorübergehend"):
        gateway.get_day("2026-11-09")


def test_server_app_failed_to_start_is_recognized() -> None:
    body = "<title>HTTP Error 500.30 - ASP.NET Core app failed to start</title>"
    message = describe_http_status(500, body)
    assert "startet auf dem Server nicht" in message
    assert "Lizenzen" not in message
