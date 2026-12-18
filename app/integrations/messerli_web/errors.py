class MesserliWebError(RuntimeError):
    """Base error for the ZERF web adapter."""


class ConfigurationError(MesserliWebError):
    pass


class CertificateError(MesserliWebError):
    pass


class OriginPolicyError(MesserliWebError):
    pass


class AuthenticationError(MesserliWebError):
    pass


class SessionExpiredError(AuthenticationError):
    pass


class ApiContractError(MesserliWebError):
    pass


class RemoteBusinessError(MesserliWebError):
    pass


class AmbiguousWriteError(MesserliWebError):
    """The server may have accepted a write before the response was lost."""


class ProjectResolutionError(RemoteBusinessError):
    pass


class CostTypeResolutionError(RemoteBusinessError):
    pass



LICENSE_HINTS = ("lizenz", "license", "licence")

HTTP_STATUS_HINTS = {
    400: "Die Webapp ist aktuell nicht erreichbar oder hat die Anfrage abgelehnt.",
    401: "Die Anmeldung wurde abgelehnt. Benutzername und Passwort prüfen.",
    403: "Zugriff verweigert. Möglicherweise fehlt die Berechtigung oder die Sitzung ist abgelaufen.",
    404: "Die Seite wurde nicht gefunden. Bitte die Webadresse prüfen.",
    408: "Die Webapp hat nicht rechtzeitig geantwortet.",
    429: "Zu viele Anfragen. Bitte kurz warten und erneut versuchen.",
    500: "Interner Fehler der Webapp. Möglicherweise sind alle Lizenzen besetzt.",
    502: "Die Webapp ist nicht erreichbar (Gateway-Fehler). Server, Netzwerk oder VPN prüfen.",
    503: "Die Webapp ist vorübergehend nicht verfügbar. Möglicherweise Wartung oder alle Lizenzen besetzt.",
    504: "Die Webapp antwortet nicht (Zeitüberschreitung am Gateway).",
}


def describe_http_status(status: int, body: str = "") -> str:
    """Verständliche Meldung für einen HTTP-Fehler inkl. möglicher Ursache."""
    lowered = (body or "").casefold()
    if "500.30" in lowered or "failed to start" in lowered:
        return (
            f"HTTP {status} – Die ZERF-Webapp startet auf dem Server nicht (Serverfehler "
            "500.30). Das betrifft alle Benutzer; bitte später erneut versuchen oder "
            "die IT informieren."
        )
    if any(hint in lowered for hint in LICENSE_HINTS):
        return (
            f"HTTP {status} – Alle ZERF-Lizenzen sind besetzt. Bitte später erneut "
            "versuchen oder eine andere ZERF-Sitzung schliessen."
        )
    hint = HTTP_STATUS_HINTS.get(status)
    if hint is None:
        hint = (
            "Fehler der Webapp. Bitte später erneut versuchen."
            if status >= 500
            else "Die Webapp hat die Anfrage abgelehnt."
        )
    return f"HTTP {status} – {hint}"


def describe_connection_error(exc: BaseException) -> str:
    """Verständliche Meldung, wenn die Webapp gar nicht antwortet."""
    import requests

    if isinstance(exc, requests.exceptions.Timeout):
        return (
            "Zeitüberschreitung – die Webapp antwortet nicht. Netzwerk/VPN prüfen "
            "oder später erneut versuchen."
        )
    import re

    text = str(exc)
    detail_match = re.search(r"\[(?:WinError|Errno) -?\d+\][^'\")\]]*", text)
    detail = detail_match.group(0).strip() if detail_match else ""
    if "10013" in text:
        return (
            "Die Verbindung wurde von Windows blockiert (Firewall bzw. Sicherheitssoftware "
            "erlaubt Messerli Helper keinen Internetzugriff). Bitte die IT bitten, "
            f"MesserliHelper.exe freizugeben. Details: {detail or text[:200]}"
        )
    if isinstance(exc, requests.exceptions.ConnectionError):
        return (
            "Die Webapp ist nicht erreichbar. Netzwerk- bzw. VPN-Verbindung und "
            "die Webadresse prüfen."
            + (f" Details: {detail}" if detail else "")
        )
    return f"Die Webapp ist nicht erreichbar: {exc}"
