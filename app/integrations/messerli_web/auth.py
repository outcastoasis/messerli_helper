from __future__ import annotations

from html.parser import HTMLParser
from typing import Protocol
from urllib.parse import urlsplit

import requests

from app.integrations.messerli_web.errors import (
    LICENSE_HINTS,
    ApiContractError,
    AuthenticationError,
    RemoteBusinessError,
    describe_connection_error,
    describe_http_status,
)


def _safe_text(response: requests.Response) -> str:
    try:
        return response.text[:4000]
    except Exception:
        return ""


def _request(client: "Requester", method: str, path: str, **kwargs) -> requests.Response:
    try:
        return client.request(method, path, **kwargs)
    except requests.exceptions.RequestException as exc:
        # Zertifikatsfehler sind bereits im Gateway in CertificateError übersetzt.
        raise RemoteBusinessError(describe_connection_error(exc)) from exc


class Requester(Protocol):
    anti_forgery_token: str

    def request(
        self, method: str, path: str, *, follow_redirects: bool = False, **kwargs
    ) -> requests.Response: ...


class _TokenParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.token = ""

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() != "input":
            return
        values = {str(key).lower(): str(value or "") for key, value in attrs}
        if values.get("name") == "__RequestVerificationToken":
            self.token = values.get("value", "")


def extract_request_verification_token(html: str) -> str:
    parser = _TokenParser()
    parser.feed(html)
    if not parser.token:
        raise ApiContractError("Das Loginformular enthält kein Request-Token.")
    return parser.token


def response_is_login_page(response: requests.Response) -> bool:
    path = urlsplit(response.url).path.rstrip("/").lower()
    content_type = response.headers.get("Content-Type", "").lower()
    return path.endswith("/account/login") or (
        "html" in content_type and "__RequestVerificationToken" in response.text
    )


def authenticate(client: Requester, username: str, password: str) -> str:
    if not username.strip() or not password:
        raise AuthenticationError("Benutzername und Passwort werden benötigt.")

    login_path = "/Account/Login?ReturnUrl=%2FZeit"
    login_page = _request(client, "GET", login_path)
    if login_page.status_code != 200:
        raise AuthenticationError(
            "Loginformular nicht erreichbar: "
            + describe_http_status(login_page.status_code, _safe_text(login_page))
        )
    form_token = extract_request_verification_token(login_page.text)

    response = _request(
        client,
        "POST",
        login_path,
        data={
            "Username": username,
            "Password": password,
            "RememberMe": "false",
            "__RequestVerificationToken": form_token,
        },
    )
    if response.status_code not in {200, 302, 303}:
        raise AuthenticationError(
            "Anmeldung fehlgeschlagen: "
            + describe_http_status(response.status_code, _safe_text(response))
        )
    if response.status_code == 200 and response_is_login_page(response):
        if any(hint in _safe_text(response).casefold() for hint in LICENSE_HINTS):
            raise AuthenticationError(describe_http_status(200, _safe_text(response)))
        raise AuthenticationError("Benutzername oder Passwort ist ungültig.")

    token_response = _request(client, "GET", "/Application/InitAntiForgery")
    if token_response.status_code != 200 or response_is_login_page(token_response):
        detail = (
            describe_http_status(token_response.status_code, _safe_text(token_response))
            if token_response.status_code != 200
            else "Die Webapp leitete nach der Anmeldung wieder zum Login weiter."
        )
        raise AuthenticationError(
            "Die ZERF-Sitzung konnte nicht initialisiert werden: " + detail
        )
    try:
        value = token_response.json()
    except ValueError:
        value = token_response.text.strip().strip('"')
    if isinstance(value, dict):
        value = value.get("Token") or value.get("token") or value.get("Value")
    if not isinstance(value, str) or not value.strip():
        raise ApiContractError("ZERF lieferte kein AJAX-Antiforgery-Token.")
    client.anti_forgery_token = value.strip()
    return username.strip()

