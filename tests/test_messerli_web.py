from __future__ import annotations

import ssl

import pytest
import requests

from app.constants import (
    CERTIFICATE_MODE_AUTOMATIC,
    CERTIFICATE_MODE_PINNED,
    CERTIFICATE_MODE_STRICT,
)
from app.integrations.messerli_web.client import MesserliWebConfig, MesserliWebGateway
from app.integrations.messerli_web.auth import authenticate
from app.integrations.messerli_web.certificate import (
    OriginPolicy,
    PinnedCertificateAdapter,
    normalize_fingerprint,
)
from app.integrations.messerli_web.errors import (
    AmbiguousWriteError,
    ApiContractError,
    AuthenticationError,
    CertificateError,
    CostTypeResolutionError,
    OriginPolicyError,
    ProjectResolutionError,
    RemoteBusinessError,
)
from app.integrations.messerli_web.mapper import (
    extract_cost_types,
    map_project,
    map_day_context,
    map_day_entries,
    normalize_cost_type_code,
    normalize_messerli_date,
    normalize_project_number,
)

PIN = "AA" * 32


def response(url: str, status: int, text: str, content_type: str = "text/html") -> requests.Response:
    item = requests.Response()
    item.url = url
    item.status_code = status
    item.headers["Content-Type"] = content_type
    item._content = text.encode("utf-8")
    return item


class AuthClient:
    anti_forgery_token = ""

    def __init__(self, login_success: bool = True) -> None:
        self.login_success = login_success
        self.calls = []

    def request(self, method, path, *, follow_redirects=False, **kwargs):
        self.calls.append((method, path, kwargs))
        if method == "GET" and path.startswith("/Account/Login"):
            return response(
                "https://zerf.example.test/Account/Login",
                200,
                '<form><input name="__RequestVerificationToken" value="FORM-TOKEN"></form>',
            )
        if method == "POST":
            if self.login_success:
                item = response("https://zerf.example.test/Account/Login", 302, "")
                item.headers["Location"] = "/Zeit"
                return item
            return response(
                "https://zerf.example.test/Account/Login",
                200,
                '<input name="__RequestVerificationToken" value="NEW">',
            )
        return response(
            "https://zerf.example.test/Application/InitAntiForgery",
            200,
            '"AJAX-TOKEN"',
            "application/json",
        )


def test_login_form_and_ajax_token_are_processed() -> None:
    client = AuthClient()
    assert authenticate(client, "tester", "secret") == "tester"
    post = client.calls[1]
    assert post[2]["data"]["__RequestVerificationToken"] == "FORM-TOKEN"
    assert client.anti_forgery_token == "AJAX-TOKEN"


def test_bad_credentials_are_reported_without_echoing_password() -> None:
    with pytest.raises(AuthenticationError) as exc:
        authenticate(AuthClient(login_success=False), "tester", "top-secret")
    assert "top-secret" not in str(exc.value)


def test_origin_policy_rejects_cross_host_redirect() -> None:
    policy = OriginPolicy("https://zerf.example.test")
    with pytest.raises(OriginPolicyError):
        policy.validate_redirect(
            "https://zerf.example.test/Account/Login", "https://evil.example/login"
        )


def test_pinned_adapter_binds_exact_fingerprint_to_tls_pool() -> None:
    adapter = PinnedCertificateAdapter(PIN)
    assert normalize_fingerprint(":".join(["AA"] * 32)) == PIN
    assert adapter.poolmanager.connection_pool_kw["assert_fingerprint"] == PIN
    assert adapter.poolmanager.connection_pool_kw["cert_reqs"] == ssl.CERT_NONE


def test_mapper_reads_day_and_ignores_total_row() -> None:
    payload = {
        "Items": [
            {"Recid": -1, "Von": "00.00", "Bis": "00.00"},
            {"Recid": 0, "Von": "00.00", "Bis": "00.00"},
            {
                "Recid": 1265165,
                "RevisionCount": 1,
                "Datum": "2026-09-07",
                "Von": "12.00",
                "Bis": "13.00",
                "Kostenart_Key": "dynamic-pause-key",
                "KostenartText": "P : Pause",
                "Status": "STATUS_OFFEN",
                "Gesperrt": False,
                "Bemerkungen": "",
            },
        ]
    }
    entries = map_day_entries(payload, "2026-09-07")
    assert len(entries) == 1
    assert entries[0].cost_type_code == "P"
    assert entries[0].start_time == "12:00"


def test_mapper_requires_items_and_extracts_dynamic_cost_codes() -> None:
    with pytest.raises(ApiContractError):
        map_day_entries({"Rows": []}, "2026-09-07")
    assert normalize_cost_type_code("30.06 : RTS | Ing. Programmierung") == "30.06"
    context = map_day_context(
        {
            "ZeitpunkteingabeFormat": 2,
            "KostenartList": [
                {
                    "Key": "installation-specific-key",
                    "Name": "30.06 : RTS | Ing. Programmierung",
                    "IsAvailable": True,
                }
            ],
        },
        "2026-09-07",
    )
    assert context.cost_types[0].key == "installation-specific-key"
    assert context.cost_types[0].code == "30.06"


@pytest.mark.parametrize(
    ("server_value", "expected"),
    [
        ("2026-09-02T00:00:00", "2026-09-02"),
        ("02.09.2026", "2026-09-02"),
        ("/Date(1788300000000+0200)/", "2026-09-02"),
    ],
)
def test_messerli_dates_are_normalized_for_delete_prechecks(
    server_value, expected
) -> None:
    assert normalize_messerli_date(server_value) == expected


def test_mapper_supports_sanitized_fields_from_live_zerf_contract() -> None:
    entries = map_day_entries(
        {
            "Items": [
                {
                    "Recid": -1,
                    "Von": "00.00",
                    "Bis": "00.00",
                },
                {
                    "Recid": 42,
                    "Auftrag": "0.31",
                    "Auftrag_Name": "RTS - Büro",
                    "Kostenart_Name": "30.07 : RTS | Ing. IBN",
                    "Von": "07.75",
                    "Bis": "08.50",
                    "ZerfStatus": "offen",
                    "Bemerkung": "IBN",
                },
            ]
        },
        "2026-09-02",
    )
    assert len(entries) == 1
    assert entries[0].project_number == "0.31"
    assert entries[0].project_display == "0.31: RTS - Büro"
    assert entries[0].cost_type_code == "30.07"
    assert entries[0].status == "offen"

    pause = map_day_entries(
        {
            "Items": [
                {
                    "Recid": 43,
                    "Auftrag": "",
                    "Auftrag_Name": "",
                    "Auftrag_Name_Mobile": "Pause",
                    "Kostenart_Name": "P : Pause",
                    "Von": "12.00",
                    "Bis": "13.00",
                    "ZerfStatus": "offen",
                    "Bemerkung": "",
                }
            ]
        },
        "2026-09-02",
    )[0]
    assert pause.project_number == ""
    assert pause.project_display == "—"

    context = map_day_context(
        {
            "DayEditSet": {
                "Auftraege": [
                    {"Recid": 31, "Name": "0.31: RTS - Büro", "IsAvailable": True}
                ],
                "InitalKostenarten": [
                    {"Key": "server-pause-key", "Name": "P : Pause", "IsAvailable": True}
                ],
            },
            "TimeFormat": {
                "ZeitpunkteingabeFormat": 2,
                "ZeitdauereingabeFormat": 2,
            },
        },
        "2026-09-02",
    )
    assert context.projects[0].number == "0.31"
    assert context.cost_types[0].key == "server-pause-key"
    assert context.cost_types[0].code == "P"
    assert context.time_input_format == 2
    assert context.duration_input_format == 2


def test_mapper_removes_zerf_remark_html_from_project_name() -> None:
    entry = map_day_entries(
        {
            "Items": [
                {
                    "Recid": 42,
                    "Auftrag": "26380.001",
                    "Auftrag_Name": (
                        "Zentralgefängnis Lenzburg - Video KVM</br>"
                        "<div class='bemerkungZusatzEinzug'> Meeting </div>"
                        "<div style='clear:both;'></div>"
                    ),
                    "Kostenart_Name": "30.03 : RTS | Meeting",
                    "Von": "08.50",
                    "Bis": "09.50",
                    "Bemerkung": "Meeting",
                }
            ]
        },
        "2026-09-02",
    )[0]

    assert entry.project_name == "Zentralgefängnis Lenzburg - Video KVM"
    assert entry.project_display == (
        "26380.001: Zentralgefängnis Lenzburg - Video KVM"
    )


@pytest.mark.parametrize(
    ("display", "number"),
    [
        ("0.31: RTS - Büro", "0.31"),
        ("26313.001: Universität Basel - BER30…", "26313.001"),
        ("25308: Neubau Naturhistorisches Museum", "25308"),
    ],
)
def test_project_numbers_are_normalized_from_display_text(
    display: str, number: str
) -> None:
    assert normalize_project_number(display) == number


def test_explicit_project_number_has_priority_over_display_text() -> None:
    project = map_project(
        {
            "Recid": 31,
            "Auftrag_Nummer": "0007-01/A",
            "Text": "WRONG: Andere Anzeige",
        }
    )
    assert project.number == "0007-01/A"


def test_cost_type_options_support_value_text_and_inverted_disabled_flag() -> None:
    items = extract_cost_types(
        {
            "KostenartList": [
                {"Key": "pause-key", "Value": "P : Pause", "Disabled": False},
                ["compensation-key", "K-ÜS : Kompensation | Gleitzeitkonto"],
                {"Key": "blocked-key", "Text": "30.07 : RTS | Ing. IBN", "Disabled": True},
            ]
        }
    )
    by_code = {item.code: item for item in items}
    assert by_code["P"].key == "pause-key"
    assert by_code["K-ÜS"].key == "compensation-key"
    assert not by_code["30.07"].is_available


def test_gateway_resolves_colon_project_via_day_projects_and_caches_reads(
    monkeypatch,
) -> None:
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT)
    )
    calls: list[str] = []

    def read(method, path, **kwargs):
        calls.append(path)
        if path.endswith("GetDayEditSet"):
            return {"AuftragList": []}
        if path.endswith("GetTimeFormat"):
            return {
                "ZeitpunkteingabeFormat": 2,
                "ZeitdauereingabeFormat": 2,
            }
        if path.endswith("GetAuftraegeByDatum"):
            assert kwargs["params"] == {
                "datum": "2026-09-02",
                "kostenartType": 1,
            }
            return {"Items": [{"Key": 31, "Text": "0.31: RTS - Büro"}]}
        raise AssertionError(f"Unerwarteter Abruf: {path}")

    monkeypatch.setattr(gateway, "_json_request", read)
    assert gateway.resolve_project("2026-09-02", "0.31").recid == 31
    assert gateway.resolve_project("2026-09-02", "0.31").recid == 31
    assert calls.count("/Zeit/Zeit/GetDayEditSet") == 1
    assert calls.count("/Zeit/Auftrag/GetAuftraegeByDatum") == 1
    assert not any(path.endswith("SearchAuftrag") for path in calls)


def test_gateway_resolves_unique_numbered_subproject_from_short_number(
    monkeypatch,
) -> None:
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT)
    )

    def read(method, path, **kwargs):
        if path.endswith("GetDayEditSet"):
            return {
                "AuftragList": [
                    {
                        "Recid": 380001,
                        "Text": "26380.001: Zentralgefängnis Lenzburg - Video KVM",
                    }
                ]
            }
        if path.endswith("GetTimeFormat"):
            return {
                "ZeitpunkteingabeFormat": 2,
                "ZeitdauereingabeFormat": 2,
            }
        raise AssertionError(f"Unerwarteter Abruf: {path}")

    monkeypatch.setattr(gateway, "_json_request", read)
    project = gateway.resolve_project("2026-09-02", "26380")
    assert project.recid == 380001
    assert project.number == "26380.001"


def test_gateway_rejects_ambiguous_numbered_subprojects(monkeypatch) -> None:
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT)
    )

    def read(method, path, **kwargs):
        if path.endswith("GetDayEditSet"):
            return {
                "AuftragList": [
                    {"Recid": 1, "Text": "26380.001: Erster Unterauftrag"},
                    {"Recid": 2, "Text": "26380.002: Zweiter Unterauftrag"},
                ]
            }
        if path.endswith("GetTimeFormat"):
            return {
                "ZeitpunkteingabeFormat": 2,
                "ZeitdauereingabeFormat": 2,
            }
        raise AssertionError(f"Unerwarteter Abruf: {path}")

    monkeypatch.setattr(gateway, "_json_request", read)
    with pytest.raises(ProjectResolutionError, match="mehrdeutig"):
        gateway.resolve_project("2026-09-02", "26380")


@pytest.mark.parametrize(
    ("search_items", "message"),
    [
        ([], "nicht gefunden"),
        (
            [
                {"Recid": 31, "Text": "0.31: RTS - Büro"},
                {"Recid": 32, "Text": "0.31: Zweiter Treffer"},
            ],
            "mehrdeutig",
        ),
    ],
)
def test_project_search_requires_exactly_one_match_and_caches_failures(
    monkeypatch, search_items, message
) -> None:
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT)
    )
    calls: list[str] = []

    def read(method, path, **kwargs):
        calls.append(path)
        if path.endswith("GetDayEditSet"):
            return {"AuftragList": []}
        if path.endswith("GetTimeFormat"):
            return {
                "ZeitpunkteingabeFormat": 2,
                "ZeitdauereingabeFormat": 2,
            }
        if path.endswith("GetAuftraegeByDatum"):
            return {"Items": []}
        if path.endswith("SearchAuftrag"):
            assert kwargs["params"] == {
                "searchString": "0.31",
                "Datum": "2026-09-02",
                "pageIndex": 0,
            }
            return {"Items": search_items}
        raise AssertionError(f"Unerwarteter Abruf: {path}")

    monkeypatch.setattr(gateway, "_json_request", read)
    for _ in range(2):
        with pytest.raises(ProjectResolutionError, match=message):
            gateway.resolve_project("2026-09-02", "0.31")
    assert calls.count("/Zeit/Auftrag/SearchAuftrag") == 1


def test_search_projects_reads_all_pages_of_real_search_envelope(monkeypatch) -> None:
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT)
    )
    pages = [
        {
            "Auftraege": {
                "Items": [
                    {"Recid": 8146, "Name": "24327.088: Lueg Sursee | Service", "Kunde": "", "IsAvailable": True}
                ],
                "PageSize": 30,
                "PageIndex": 0,
                "Count": 2,
                "HasMorePages": True,
            },
            "AdressenTyp": "Zustell/Versandadresse",
        },
        {
            "Auftraege": {
                "Items": [{"Recid": 2728, "Name": "0.31: RTS - Büro", "IsAvailable": True}],
                "PageSize": 30,
                "PageIndex": 1,
                "Count": 2,
                "HasMorePages": False,
            },
        },
    ]
    requested_pages = []

    def read(method, path, **kwargs):
        assert path == "/Zeit/Auftrag/SearchAuftrag"
        assert kwargs["params"]["searchString"] == "lueg"
        requested_pages.append(kwargs["params"]["pageIndex"])
        return pages[kwargs["params"]["pageIndex"]]

    monkeypatch.setattr(gateway, "_json_request", read)

    projects = gateway.search_projects("2026-11-09", " lueg ")

    assert requested_pages == [0, 1]
    assert [(item.number, item.name) for item in projects] == [
        ("0.31", "RTS - Büro"),
        ("24327.088", "Lueg Sursee | Service"),
    ]


def test_gateway_caches_general_and_project_cost_types(monkeypatch) -> None:
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT)
    )
    calls: list[str] = []

    def read(method, path, **kwargs):
        calls.append(path)
        if path.endswith("GetDayEditSet"):
            return {
                "KostenartList": [{"Key": "pause", "Text": "P : Pause"}]
            }
        if path.endswith("GetTimeFormat"):
            return {
                "ZeitpunkteingabeFormat": 2,
                "ZeitdauereingabeFormat": 2,
            }
        if path.endswith("GetDetailsByAuftrag"):
            assert kwargs["params"] == {
                "recidAuftrag": 31,
                "Datum": "2026-09-02",
                "kostenartType": 1,
            }
            return {
                "KostenartList": [
                    {"Key": "ibn", "Text": "30.07 : RTS | Ing. IBN"}
                ]
            }
        raise AssertionError(f"Unerwarteter Abruf: {path}")

    monkeypatch.setattr(gateway, "_json_request", read)
    assert gateway.get_cost_types("2026-09-02", None)[0].code == "P"
    assert gateway.get_cost_types("2026-09-02", None)[0].key == "pause"
    assert gateway.get_cost_types("2026-09-02", 31)[0].code == "30.07"
    assert gateway.get_cost_types("2026-09-02", 31)[0].key == "ibn"
    gateway.get_cost_types("2026-09-02", 31)
    assert calls.count("/Zeit/Zeit/GetDayEditSet") == 1
    assert calls.count("/Zeit/Auftrag/GetDetailsByAuftrag") == 1


@pytest.mark.parametrize("project_payload", [{}, {"KostenartList": []}, {"KostenartList": [{"Text": "P : Pause"}]}])
def test_empty_project_cost_types_never_fall_back_to_general(monkeypatch, project_payload):
    gateway = MesserliWebGateway(MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT))
    context = map_day_context({
        "KostenartList": [{"Key": "general-p", "Text": "P : Pause"}],
        "ZeitpunkteingabeFormat": 2, "ZeitdauereingabeFormat": 2,
    }, "2026-09-07")
    monkeypatch.setattr(gateway, "get_day_context", lambda day: context)
    calls = []

    def read(method, path, **kwargs):
        calls.append(path)
        assert method == "GET" and path.endswith("GetDetailsByAuftrag")
        return project_payload

    monkeypatch.setattr(gateway, "_json_request", read)
    for _ in range(2):
        with pytest.raises(CostTypeResolutionError, match="keine Kostenarten"):
            gateway.get_cost_types("2026-09-07", 77)
    assert len(calls) == 1
    assert gateway.get_cost_types("2026-09-07", None)[0].key == "general-p"
    gateway.close()


@pytest.mark.parametrize("status,body,content_type,error_type", [
    (200, "{", "application/json", ApiContractError),
    (200, "{}", "application/json", ApiContractError),
    (200, "<html>Error</html>", "text/html", ApiContractError),
    (503, "unavailable", "text/plain", RemoteBusinessError),
])
def test_set_time_error_responses_are_not_retried(status, body, content_type, error_type):
    gateway = MesserliWebGateway(MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT))
    gateway.session = FakeSession([response(
        "https://zerf.example.test/Zeit/Zeit/SetZeit", status, body, content_type
    )])
    gateway._authenticated = True
    gateway.anti_forgery_token = "TEST-TOKEN"
    with pytest.raises(error_type):
        gateway.set_time({"Recid": 0})
    assert len(gateway.session.calls) == 1


def test_truncated_write_response_is_ambiguous_and_never_retried():
    gateway = MesserliWebGateway(MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT))
    gateway.session = FakeSession([requests.exceptions.ChunkedEncodingError("truncated")])
    gateway._authenticated = True
    gateway.anti_forgery_token = "TEST-TOKEN"
    with pytest.raises(AmbiguousWriteError):
        gateway.set_time({"Recid": 0})
    assert len(gateway.session.calls) == 1


class FakeSession:
    def __init__(self, outcomes) -> None:
        self.outcomes = list(outcomes)
        self.calls = []
        self.headers = {}

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def close(self):
        pass


def test_strict_certificate_failure_is_not_silently_accepted() -> None:
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT)
    )
    gateway.session = FakeSession([requests.exceptions.SSLError("expired")])
    with pytest.raises(CertificateError):
        gateway.request("GET", "/Account/Login")


def test_automatic_mode_falls_back_to_pin_only_for_safe_probe(monkeypatch) -> None:
    strict = FakeSession([requests.exceptions.SSLError("untrusted")])
    pinned_response = response(
        "https://zerf.example.test/Account/Login", 200, "<html></html>"
    )
    pinned = FakeSession([pinned_response])

    def sessions(mode, fingerprint=""):
        return strict if mode == CERTIFICATE_MODE_STRICT else pinned

    monkeypatch.setattr("app.integrations.messerli_web.client.build_session", sessions)
    gateway = MesserliWebGateway(
        MesserliWebConfig(
            "https://zerf.example.test", CERTIFICATE_MODE_AUTOMATIC, PIN
        )
    )
    assert gateway.request("GET", "/Account/Login") is pinned_response
    assert gateway.active_certificate_mode == CERTIFICATE_MODE_PINNED
    assert len(strict.calls) == len(pinned.calls) == 1


def test_web_address_is_configurable_and_required() -> None:
    config = MesserliWebConfig("https://other.example", CERTIFICATE_MODE_PINNED, PIN)
    assert config.base_url == "https://other.example"
    with pytest.raises(RuntimeError, match="Webadresse"):
        MesserliWebConfig("", CERTIFICATE_MODE_STRICT)
    with pytest.raises(RuntimeError, match="(?i)fingerabdruck"):
        MesserliWebConfig("https://other.example", CERTIFICATE_MODE_PINNED, "")


def test_automatic_mode_without_fingerprint_never_falls_back_to_pinning(
    monkeypatch,
) -> None:
    strict = FakeSession(
        [requests.exceptions.SSLError("self signed certificate")]
    )
    created_modes = []

    def sessions(mode, fingerprint=""):
        created_modes.append(mode)
        return strict

    monkeypatch.setattr("app.integrations.messerli_web.client.build_session", sessions)
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_AUTOMATIC, "")
    )
    with pytest.raises(RuntimeError, match="Zertifikat"):
        gateway.request("GET", "/Account/Login")
    assert created_modes == [CERTIFICATE_MODE_STRICT]
    assert gateway.active_certificate_mode == CERTIFICATE_MODE_STRICT


def test_write_connection_loss_is_ambiguous_and_never_blindly_retried() -> None:
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT)
    )
    session = FakeSession([requests.exceptions.ConnectionError("lost")])
    gateway.session = session
    gateway._authenticated = True
    gateway.anti_forgery_token = "TOKEN"
    with pytest.raises(AmbiguousWriteError):
        gateway.set_time({"Recid": 0})
    assert len(session.calls) == 1


def test_delete_time_uses_confirmed_route_day_and_write_guards(monkeypatch) -> None:
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT)
    )
    gateway._authenticated = True
    gateway.anti_forgery_token = "TOKEN"
    calls = []

    def request(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return None

    monkeypatch.setattr(gateway, "_json_request", request)
    gateway.delete_time(42, "2026-09-02")

    assert calls == [
        (
            "POST",
            "/Zeit/Zeit/DeleteZeit/42",
            {
                "data": {"Datum": "2026-09-02"},
                "retry_login": False,
                "is_write": True,
                "allow_empty_response": True,
            },
        )
    ]


def test_delete_connection_loss_is_ambiguous_and_never_retried() -> None:
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT)
    )
    gateway.session = FakeSession([requests.exceptions.Timeout("lost")])
    gateway._authenticated = True
    gateway.anti_forgery_token = "TOKEN"

    with pytest.raises(AmbiguousWriteError):
        gateway.delete_time(42, "2026-09-02")

    assert len(gateway.session.calls) == 1


def test_html_instead_of_json_is_a_contract_error() -> None:
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT)
    )
    gateway.session = FakeSession(
        [response("https://zerf.example.test/Zeit/Zeit/GetDayListSet", 200, "<h1>Error</h1>")]
    )
    with pytest.raises(ApiContractError, match="statt JSON"):
        gateway.get_day("2026-09-07")


def test_expired_read_session_reauthenticates_exactly_once() -> None:
    login_redirect = response(
        "https://zerf.example.test/Account/Login", 302, ""
    )
    login_redirect.headers["Location"] = "/Zeit"
    session = FakeSession(
        [
            response(
                "https://zerf.example.test/Account/Login",
                200,
                '<input name="__RequestVerificationToken" value="EXPIRED">',
            ),
            response(
                "https://zerf.example.test/Account/Login",
                200,
                '<input name="__RequestVerificationToken" value="FORM">',
            ),
            login_redirect,
            response(
                "https://zerf.example.test/Application/InitAntiForgery",
                200,
                '"NEW-AJAX"',
                "application/json",
            ),
            response(
                "https://zerf.example.test/Zeit/Zeit/GetDayListSet",
                200,
                '{"Items": []}',
                "application/json",
            ),
        ]
    )
    gateway = MesserliWebGateway(
        MesserliWebConfig("https://zerf.example.test", CERTIFICATE_MODE_STRICT)
    )
    gateway.session = session
    gateway.username = "tester"
    gateway._password = "secret"

    assert gateway.get_day("2026-09-07") == []
    day_calls = [call for call in session.calls if "GetDayListSet" in call[1]]
    assert len(day_calls) == 2
    assert day_calls[-1][2]["headers"]["__AntiForgeryHeader"] == "NEW-AJAX"
