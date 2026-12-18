from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable
from urllib.parse import urlsplit

import requests

from app.constants import (
    CERTIFICATE_MODE_AUTOMATIC,
    CERTIFICATE_MODE_PINNED,
    CERTIFICATE_MODE_STRICT,
)
from app.integrations.messerli_web.auth import authenticate, response_is_login_page
from app.integrations.messerli_web.certificate import (
    OriginPolicy,
    build_session,
    certificate_error,
    normalize_fingerprint,
)
from app.integrations.messerli_web.errors import (
    AmbiguousWriteError,
    ApiContractError,
    AuthenticationError,
    CertificateError,
    ConfigurationError,
    CostTypeResolutionError,
    ProjectResolutionError,
    RemoteBusinessError,
    SessionExpiredError,
    describe_connection_error,
    describe_http_status,
)
from app.integrations.messerli_web.mapper import (
    extract_cost_types,
    extract_projects,
    map_day_context,
    map_expense,
    map_day_entries,
    map_set_time_result,
    map_time_entry,
    normalize_project_number,
)
from app.integrations.messerli_web.models import (
    ConnectionStatus,
    RemoteCostType,
    RemoteDayContext,
    RemoteExpense,
    RemoteProject,
    RemoteTimeEntry,
    SetTimeResult,
)

logger = logging.getLogger(__name__)


def _as_positive_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _matching_projects(
    projects: list[RemoteProject] | tuple[RemoteProject, ...], requested: str
) -> list[RemoteProject]:
    """Match a full Auftrag number, or a unique numbered sub-Auftrag."""
    exact = [
        item
        for item in projects
        if normalize_project_number(item.number).casefold() == requested
    ]
    if exact:
        return exact
    prefix = f"{requested}."
    return [
        item
        for item in projects
        if normalize_project_number(item.number).casefold().startswith(prefix)
    ]


@dataclass(frozen=True, slots=True)
class MesserliWebConfig:
    base_url: str
    certificate_mode: str = CERTIFICATE_MODE_AUTOMATIC
    certificate_fingerprint: str = ""
    connect_timeout: float = 8.0
    read_timeout: float = 20.0

    def __post_init__(self) -> None:
        if not self.base_url.strip():
            raise ConfigurationError(
                "Bitte zuerst die Webadresse der ZERF-Webapp unter "
                "„Verbindung konfigurieren“ eintragen."
            )
        OriginPolicy(self.base_url)
        if self.certificate_mode == CERTIFICATE_MODE_PINNED:
            # Der Fingerabdruck gehört zum Zertifikat der konfigurierten Adresse.
            normalize_fingerprint(self.certificate_fingerprint)
        elif (
            self.certificate_mode == CERTIFICATE_MODE_AUTOMATIC
            and self.certificate_fingerprint.strip()
        ):
            normalize_fingerprint(self.certificate_fingerprint)

    @property
    def has_fingerprint(self) -> bool:
        return bool(self.certificate_fingerprint.strip())


class MesserliWebGateway:
    """Adapter for the confirmed JSON endpoints of the active ZERF web app."""

    def __init__(self, config: MesserliWebConfig) -> None:
        self.config = config
        self.origin_policy = OriginPolicy(config.base_url)
        initial_mode = (
            CERTIFICATE_MODE_STRICT
            if config.certificate_mode == CERTIFICATE_MODE_AUTOMATIC
            else config.certificate_mode
        )
        self.session = build_session(initial_mode, config.certificate_fingerprint)
        self.active_certificate_mode = initial_mode
        self.anti_forgery_token = ""
        self.username = ""
        self._password = ""
        self._authenticated = False
        self._day_context_cache: dict[str, RemoteDayContext] = {}
        self._projects_cache: dict[str, tuple[RemoteProject, ...]] = {}
        self._resolved_project_cache: dict[tuple[str, str], RemoteProject] = {}
        self._project_search_cache: dict[
            tuple[str, str], tuple[RemoteProject, ...]
        ] = {}
        self._time_format_cache: dict[str, Any] | None = None
        self._cost_types_cache: dict[
            tuple[str, int | None], tuple[RemoteCostType, ...]
        ] = {}

    @property
    def timeout(self) -> tuple[float, float]:
        return (self.config.connect_timeout, self.config.read_timeout)

    def close(self) -> None:
        self.session.close()
        self._password = ""
        self.anti_forgery_token = ""

    def __enter__(self) -> "MesserliWebGateway":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        follow_redirects: bool = False,
        **kwargs,
    ) -> requests.Response:
        url = path if path.lower().startswith("https://") else self.origin_policy.url(path)
        self.origin_policy.validate_url(url)
        kwargs.pop("allow_redirects", None)
        kwargs.setdefault("timeout", self.timeout)
        response = self._send(method.upper(), url, **kwargs)

        redirects = 0
        while response.is_redirect:
            location = response.headers.get("Location", "")
            if not location:
                raise ApiContractError("ZERF-Weiterleitung ohne Ziel.")
            target = self.origin_policy.validate_redirect(response.url, location)
            if not follow_redirects:
                break
            redirects += 1
            if redirects > 5:
                raise ApiContractError("Zu viele ZERF-Weiterleitungen.")
            next_method = method.upper()
            next_kwargs = dict(kwargs)
            if response.status_code in {302, 303} and next_method != "HEAD":
                next_method = "GET"
                next_kwargs.pop("data", None)
                next_kwargs.pop("json", None)
            response = self._send(next_method, target, **next_kwargs)
        return response

    def _send(self, method: str, url: str, **kwargs) -> requests.Response:
        try:
            return self.session.request(
                method, url, allow_redirects=False, **kwargs
            )
        except requests.exceptions.SSLError as exc:
            if (
                self.config.certificate_mode == CERTIFICATE_MODE_AUTOMATIC
                and self.config.has_fingerprint
                and self.active_certificate_mode == CERTIFICATE_MODE_STRICT
                and method in {"GET", "HEAD"}
            ):
                self.session.close()
                self.session = build_session(
                    CERTIFICATE_MODE_PINNED, self.config.certificate_fingerprint
                )
                self.active_certificate_mode = CERTIFICATE_MODE_PINNED
                try:
                    return self.session.request(
                        method, url, allow_redirects=False, **kwargs
                    )
                except requests.exceptions.SSLError as pinned_exc:
                    raise certificate_error(pinned_exc) from pinned_exc
            raise certificate_error(exc) from exc

    def login(self, username: str, password: str) -> ConnectionStatus:
        try:
            authenticated_user = authenticate(self, username, password)
        except CertificateError:
            raise
        self.username = authenticated_user
        self._password = password
        self._authenticated = True
        return ConnectionStatus(
            reachable=True,
            certificate_mode=self.active_certificate_mode,
            certificate_verified=True,
            authenticated=True,
            username=self.username,
            message="Verbindung, Zertifikat und Anmeldung erfolgreich.",
        )

    def test_connection(self, day: str | None = None) -> ConnectionStatus:
        self._validate_day(day or date.today().isoformat())
        self.get_day(day or date.today().isoformat())
        return ConnectionStatus(
            reachable=True,
            certificate_mode=self.active_certificate_mode,
            certificate_verified=True,
            authenticated=self._authenticated,
            username=self.username,
            message="Tagesabruf erfolgreich.",
        )

    def _json_request(
        self,
        method: str,
        path: str,
        *,
        retry_login: bool = True,
        is_write: bool = False,
        allow_empty_response: bool = False,
        **kwargs,
    ) -> Any:
        headers = dict(kwargs.pop("headers", {}))
        if self.anti_forgery_token:
            headers["__AntiForgeryHeader"] = self.anti_forgery_token
        try:
            response = self.request(method, path, headers=headers, **kwargs)
        except requests.exceptions.RequestException as exc:
            if is_write:
                raise AmbiguousWriteError(
                    "Die ZERF-Schreibantwort blieb unklar; vor einem neuen Versuch "
                    "muss der Tag erneut gelesen werden."
                ) from exc
            raise RemoteBusinessError(describe_connection_error(exc)) from exc

        if response.status_code in {401, 403} or response_is_login_page(response):
            if retry_login and not is_write and self.username and self._password:
                authenticate(self, self.username, self._password)
                return self._json_request(
                    method,
                    path,
                    retry_login=False,
                    is_write=is_write,
                    headers=headers,
                    **kwargs,
                )
            raise SessionExpiredError("Die ZERF-Sitzung ist abgelaufen.")
        if response.status_code >= 400:
            try:
                body = response.text[:4000]
            except Exception:
                body = ""
            raise RemoteBusinessError(describe_http_status(response.status_code, body))
        if allow_empty_response and not response.content.strip():
            return None
        content_type = response.headers.get("Content-Type", "").lower()
        if "json" not in content_type:
            raise ApiContractError("ZERF lieferte HTML oder einen unbekannten Inhalt statt JSON.")
        try:
            return response.json()
        except ValueError as exc:
            raise ApiContractError("ZERF lieferte ungültiges JSON.") from exc

    @staticmethod
    def _validate_day(day: str) -> str:
        try:
            parsed = date.fromisoformat(day)
        except ValueError as exc:
            raise ValueError("Datum muss YYYY-MM-DD entsprechen.") from exc
        normalized = parsed.isoformat()
        if normalized != day:
            raise ValueError("Datum muss ein reiner ISO-Kalendertag sein.")
        return normalized

    def get_day(self, day: str) -> list[RemoteTimeEntry]:
        day = self._validate_day(day)
        payload = self._json_request(
            "GET", "/Zeit/Zeit/GetDayListSet", params={"Datum": day}
        )
        return map_day_entries(payload, day)

    def get_time_entry(self, remote_id: int) -> RemoteTimeEntry:
        if remote_id <= 0:
            raise ValueError("Remote-ID muss positiv sein.")
        payload = self._json_request("GET", f"/Zeit/Zeit/GetZeit/{remote_id}")
        data = payload.get("Zeit", payload) if isinstance(payload, dict) else payload
        if not isinstance(data, dict):
            raise ApiContractError("GetZeit lieferte keinen Zeiteintrag.")
        return map_time_entry(data)

    def get_day_context(self, day: str) -> RemoteDayContext:
        day = self._validate_day(day)
        cached = self._day_context_cache.get(day)
        if cached is not None:
            return cached
        payload = self._json_request(
            "POST", "/Zeit/Zeit/GetDayEditSet", data={"Datum": day}
        )
        if self._time_format_cache is None:
            time_format_payload = self._json_request(
                "GET", "/Zeit/Zeit/GetTimeFormat"
            )
            if not isinstance(time_format_payload, dict):
                raise ApiContractError("GetTimeFormat lieferte kein JSON-Objekt.")
            self._time_format_cache = time_format_payload
        context = map_day_context(
            {"DayEditSet": payload, "TimeFormat": self._time_format_cache}, day
        )
        self._day_context_cache[day] = context
        return context

    def get_projects(self, day: str) -> list[RemoteProject]:
        day = self._validate_day(day)
        cached = self._projects_cache.get(day)
        if cached is not None:
            return list(cached)
        projects = {item.recid: item for item in self.get_day_context(day).projects}
        try:
            payload = self._json_request(
                "GET",
                "/Zeit/Auftrag/GetAuftraegeByDatum",
                params={"datum": day, "kostenartType": 1},
            )
        except RemoteBusinessError:
            # Some ZERF variants expose only SearchAuftrag. Resolution continues
            # with that read-only endpoint instead of failing the inspection.
            payload = {}
        projects.update({item.recid: item for item in extract_projects(payload)})
        result = tuple(
            sorted(projects.values(), key=lambda item: (item.number.casefold(), item.recid))
        )
        self._projects_cache[day] = result
        return list(result)

    def search_projects(
        self,
        day: str,
        search_text: str = "",
        *,
        max_pages: int = 20,
        on_page: Callable[[int, int], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> list[RemoteProject]:
        """Aufträge über die ZERF-Auftragssuche lesen (seitenweise, je ca. 30 Treffer).

        GetAuftraegeByDatum liefert in der produktiven Installation keine Aufträge;
        die Suche ist der Weg, den auch der ZERF-Webclient benutzt. Ohne Suchbegriff
        liefert ZERF nur eine kleine Auswahl (zuletzt verwendete Aufträge).
        """
        day = self._validate_day(day)
        found: dict[int, RemoteProject] = {}
        pages = 0
        for page in range(max_pages):
            if should_cancel is not None and should_cancel():
                break
            payload = self._json_request(
                "GET",
                "/Zeit/Auftrag/SearchAuftrag",
                params={"searchString": search_text.strip(), "Datum": day, "pageIndex": page},
            )
            pages += 1
            found.update({item.recid: item for item in extract_projects(payload)})
            if on_page is not None:
                on_page(page + 1, len(found))
            envelope = payload.get("Auftraege") if isinstance(payload, dict) else None
            if not isinstance(envelope, dict) or not envelope.get("HasMorePages"):
                break
        logger.info(
            "ZERF SearchAuftrag day=%s search_len=%s pages=%s results=%s",
            day,
            len(search_text.strip()),
            pages,
            len(found),
        )
        return sorted(found.values(), key=lambda item: (item.number.casefold(), item.recid))

    def resolve_project(self, day: str, project_number: str) -> RemoteProject:
        day = self._validate_day(day)
        normalized = normalize_project_number(project_number).casefold()
        if not normalized:
            raise ProjectResolutionError("Die Auftragsnummer ist leer.")
        cached = self._resolved_project_cache.get((day, normalized))
        if cached is not None:
            return cached
        context = self.get_day_context(day)
        matches = _matching_projects(context.projects, normalized)
        if not matches:
            matches = _matching_projects(self.get_projects(day), normalized)
        if not matches:
            search_key = (day, normalized)
            search_results = self._project_search_cache.get(search_key)
            if search_results is None:
                payload = self._json_request(
                    "GET",
                    "/Zeit/Auftrag/SearchAuftrag",
                    params={
                        "searchString": project_number.strip(),
                        "Datum": day,
                        "pageIndex": 0,
                    },
                )
                search_results = tuple(extract_projects(payload))
                self._project_search_cache[search_key] = search_results
            matches = _matching_projects(search_results, normalized)
        if len(matches) != 1:
            qualifier = "nicht gefunden" if not matches else "mehrdeutig"
            raise ProjectResolutionError(
                f"Auftrag {project_number!r} ist in ZERF {qualifier}."
            )
        self._resolved_project_cache[(day, normalized)] = matches[0]
        return matches[0]

    def get_cost_types(
        self, day: str, project_recid: int | None
    ) -> list[RemoteCostType]:
        day = self._validate_day(day)
        cache_key = (day, project_recid)
        cached = self._cost_types_cache.get(cache_key)
        if cached is not None:
            if not cached:
                raise CostTypeResolutionError("ZERF lieferte keine Kostenarten.")
            return list(cached)
        context = self.get_day_context(day)
        result = list(context.cost_types)
        if project_recid is not None:
            payload = self._json_request(
                "GET",
                "/Zeit/Auftrag/GetDetailsByAuftrag",
                params={
                    "recidAuftrag": project_recid,
                    "Datum": day,
                    "kostenartType": 1,
                },
            )
            result = extract_cost_types(payload)
        if not result:
            self._cost_types_cache[cache_key] = ()
            raise CostTypeResolutionError("ZERF lieferte keine Kostenarten.")
        deduplicated = {
            (item.code.casefold(), item.key): item for item in result
        }
        cached_result = tuple(
            sorted(
                deduplicated.values(),
                key=lambda item: (item.code.casefold(), item.name.casefold(), item.key),
            )
        )
        self._cost_types_cache[cache_key] = cached_result
        return list(cached_result)

    def set_time(self, payload: dict[str, Any]) -> SetTimeResult:
        if not self._authenticated or not self.anti_forgery_token:
            raise AuthenticationError("Vor SetZeit ist eine bestätigte Anmeldung erforderlich.")
        response_payload = self._json_request(
            "POST",
            "/Zeit/Zeit/SetZeit",
            data=payload,
            retry_login=False,
            is_write=True,
        )
        result = map_set_time_result(response_payload)
        if result.error_message:
            raise RemoteBusinessError(result.error_message)
        logger.info("ZERF SetZeit returned remote_id=%s", result.remote_id)
        return result

    # ------------------------------------------------------------------ Spesen
    # Spesen liegen im Bereich "Zeit" unter dem Controller "Spesen" und nutzen
    # bei Aufträgen/Kostenarten kostenartType=2 (Zeiten: 1).
    def get_expense_day(self, day: str) -> list[RemoteExpense]:
        day = self._validate_day(day)
        payload = self._json_request(
            "GET", "/Zeit/Spesen/GetDayListSet", params={"Datum": day}
        )
        items = payload.get("Items") if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            raise ApiContractError("Spesen-Tagesliste enthält keine Items-Liste.")
        result = []
        for item in items:
            if not isinstance(item, dict) or _as_positive_int(item.get("Recid")) <= 0:
                continue  # Totalzeile (Recid -1)
            result.append(self.get_expense(_as_positive_int(item.get("Recid")), day))
        return result

    def get_expense(self, remote_id: int, day: str = "") -> RemoteExpense:
        if remote_id <= 0:
            raise ValueError("Remote-ID muss positiv sein.")
        payload = self._json_request("GET", f"/Zeit/Spesen/GetSpesen/{remote_id}")
        if not isinstance(payload, dict):
            raise ApiContractError("GetSpesen lieferte keine Spese.")
        return map_expense(payload, day)

    def get_expense_cost_types(
        self, day: str, project_recid: int
    ) -> tuple[list[RemoteCostType], dict[str, Any]]:
        """Spesenarten eines Auftrags und die Ansatz-Info der Vorauswahl."""
        day = self._validate_day(day)
        payload = self._json_request(
            "GET",
            "/Zeit/Auftrag/GetDetailsByAuftrag",
            params={"recidAuftrag": project_recid, "Datum": day, "kostenartType": 2},
        )
        info = payload.get("KostenartInfo") if isinstance(payload, dict) else None
        return extract_cost_types(payload), info if isinstance(info, dict) else {}

    def get_expense_rate(
        self, day: str, project_recid: int, cost_type_key: str
    ) -> float | None:
        """Ansatz (z.B. CHF 16.00) einer Spesenart; None, wenn ZERF keinen liefert."""
        day = self._validate_day(day)
        try:
            payload = self._json_request(
                "GET",
                "/Zeit/Auftrag/GetKostenartInfo",
                params={
                    "recidAuftrag": project_recid,
                    "kostenartKey": cost_type_key,
                    "datum": day,
                },
            )
        except (RemoteBusinessError, ApiContractError):
            return None
        if isinstance(payload, dict):
            info = payload.get("KostenartInfo", payload)
            if isinstance(info, dict) and info.get("Ansatz") not in (None, ""):
                try:
                    return float(str(info["Ansatz"]).replace(",", "."))
                except ValueError:
                    return None
        return None

    def set_expense(self, payload: dict[str, Any]) -> int:
        if not self._authenticated or not self.anti_forgery_token:
            raise AuthenticationError("Vor SetSpesen ist eine bestätigte Anmeldung erforderlich.")
        response = self._json_request(
            "POST",
            "/Zeit/Spesen/SetSpesen",
            data=payload,
            retry_login=False,
            is_write=True,
        )
        if not isinstance(response, dict):
            raise ApiContractError("SetSpesen-Antwort ist kein JSON-Objekt.")
        error = str(response.get("ErrorMessage") or "").strip()
        if error:
            raise RemoteBusinessError(error)
        remote_id = _as_positive_int(response.get("RecId") or response.get("Recid"))
        if remote_id <= 0:
            raise ApiContractError("SetSpesen-Antwort enthält keine RecId.")
        logger.info("ZERF SetSpesen returned remote_id=%s", remote_id)
        return remote_id

    def delete_expense(self, remote_id: int, day: str) -> None:
        if remote_id <= 0:
            raise ValueError("Remote-ID muss positiv sein.")
        day = self._validate_day(day)
        if not self._authenticated or not self.anti_forgery_token:
            raise AuthenticationError(
                "Vor DeleteSpesen ist eine bestätigte Anmeldung erforderlich."
            )
        payload = self._json_request(
            "POST",
            f"/Zeit/Spesen/DeleteSpesen/{remote_id}",
            data={"Datum": day},
            retry_login=False,
            is_write=True,
            allow_empty_response=True,
        )
        if isinstance(payload, dict):
            error = str(payload.get("ErrorMessage") or "").strip()
            if error:
                raise RemoteBusinessError(error)
        logger.info("ZERF DeleteSpesen returned remote_id=%s date=%s", remote_id, day)

    def delete_time(self, remote_id: int, day: str) -> None:
        if remote_id <= 0:
            raise ValueError("Remote-ID muss positiv sein.")
        day = self._validate_day(day)
        if not self._authenticated or not self.anti_forgery_token:
            raise AuthenticationError(
                "Vor DeleteZeit ist eine bestätigte Anmeldung erforderlich."
            )
        payload = self._json_request(
            "POST",
            f"/Zeit/Zeit/DeleteZeit/{remote_id}",
            data={"Datum": day},
            retry_login=False,
            is_write=True,
            allow_empty_response=True,
        )
        if isinstance(payload, dict):
            error = str(payload.get("ErrorMessage") or "").strip()
            if error:
                raise RemoteBusinessError(error)
        logger.info("ZERF DeleteZeit returned remote_id=%s date=%s", remote_id, day)
