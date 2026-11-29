from __future__ import annotations

import html
import re
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from typing import Any

from app.integrations.messerli_web.errors import ApiContractError
from app.integrations.messerli_web.models import (
    RemoteCostType,
    RemoteDayContext,
    RemoteExpense,
    RemoteProject,
    RemoteTimeEntry,
    SetTimeResult,
)
from app.utils.time_utils import parse_messerli_time


def _value(mapping: dict[str, Any], *names: str, default=None):
    lowered = {str(key).lower(): value for key, value in mapping.items()}
    for name in names:
        if name.lower() in lowered:
            return lowered[name.lower()]
    return default


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_option_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return {"Key": value[0], "Text": value[1]}
    return {}


def _as_int(value: Any, *, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "ja"}
    return bool(value)


def _recursive_value(payload: Any, *names: str):
    wanted = {name.casefold() for name in names}
    if isinstance(payload, dict):
        for key, value in payload.items():
            if str(key).casefold() in wanted:
                return value
        for value in payload.values():
            found = _recursive_value(value, *names)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = _recursive_value(value, *names)
            if found is not None:
                return found
    return None


def normalize_cost_type_code(value: str) -> str:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return ""
    return text.split(":", 1)[0].strip()


def normalize_project_number(value: str) -> str:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return ""
    return text.split(":", 1)[0].strip()


def _clean_project_name(value: Any) -> str:
    """Remove the remark markup that ZERF appends to Auftrag_Name."""
    text = html.unescape(str(value or ""))
    text = re.split(r"</?\s*br\s*/?>|<\s*div\b", text, maxsplit=1, flags=re.IGNORECASE)[0]
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.split())


def normalize_messerli_date(value: Any, fallback: str = "") -> str:
    text = str(value or "").strip()
    iso_match = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
    if iso_match:
        return iso_match.group(1)
    dot_match = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", text)
    if dot_match:
        day, month, year = dot_match.groups()
        return f"{year}-{month}-{day}"
    dotnet_match = re.match(
        r"^/Date\((-?\d+)(?:([+-])(\d{2})(\d{2}))?\)/$", text
    )
    if dotnet_match:
        milliseconds, sign, hours, minutes = dotnet_match.groups()
        instant = datetime.fromtimestamp(
            int(milliseconds) / 1000, tz=timezone.utc
        )
        if sign and hours and minutes:
            offset = timedelta(hours=int(hours), minutes=int(minutes))
            if sign == "-":
                offset = -offset
            instant = instant.astimezone(timezone(offset))
        return instant.date().isoformat()
    return fallback or text[:10]


def map_cost_type(payload: Any) -> RemoteCostType:
    mapping = _as_option_mapping(payload)
    key = str(
        _value(mapping, "Key", "Kostenart_Key", "Value", default="") or ""
    ).strip()
    name = str(
        _value(mapping, "Name", "Text", "Bezeichnung", "Label", default="") or ""
    ).strip()
    if not name and _value(mapping, "Key", "Kostenart_Key", default=None) is not None:
        name = str(_value(mapping, "Value", default="") or "").strip()
    code = normalize_cost_type_code(
        str(_value(mapping, "Code", default="") or "") or name
    )
    if not key or not code:
        raise ApiContractError("Eine ZERF-Kostenart enthält weder Schlüssel noch sichtbaren Code.")
    available = _value(mapping, "IsAvailable", "Verfuegbar", default=None)
    if available is None:
        disabled = _value(mapping, "Disabled", default=None)
        available = True if disabled is None else not _as_bool(disabled)
    return RemoteCostType(
        key=key,
        code=code,
        name=name or code,
        is_available=_as_bool(available),
        is_regie=_as_bool(_value(mapping, "IsRegie", "Regie", default=False)),
    )


def map_project(payload: Any) -> RemoteProject:
    payload = _as_option_mapping(payload)
    recid = _as_int(_value(payload, "Recid", "RecId", "Key", "Value"))
    explicit_number = _value(
        payload, "Number", "Nummer", "AuftragNr", "Auftrag_Nummer", default=None
    )
    display = _clean_project_name(
        _value(payload, "Text", "Label", "Name", default="")
    )
    if not display and _value(payload, "Recid", "RecId", "Key", default=None) is not None:
        display = _clean_project_name(_value(payload, "Value", default=""))
    number = normalize_project_number(
        str(explicit_number) if explicit_number is not None else display
    )
    name = _clean_project_name(
        _value(payload, "Description", "Bezeichnung", default="")
    )
    if not name and display:
        name = display.split(":", 1)[1].strip() if ":" in display else display
    if not recid or not number:
        raise ApiContractError("Ein ZERF-Auftrag enthält keine ID oder Nummer.")
    customer = _clean_project_name(_value(payload, "Kunde", "Customer", default="") or "")
    return RemoteProject(recid=recid, number=number, name=name, customer=customer)


def _extract_project(entry: dict[str, Any]) -> tuple[int | None, str, str]:
    nested = _as_dict(_value(entry, "Auftrag", "Project", default={}))
    recid = _as_int(
        _value(entry, "Auftrag_Recid", "AuftragRecid", "ProjectRecid"), default=0
    ) or _as_int(_value(nested, "Recid", "RecId", "Key", "Value"), default=0)
    explicit_number = _value(
        entry,
        "Auftrag_Nummer",
        "AuftragNummer",
        "ProjectNumber",
        default=None,
    )
    raw_project = _value(entry, "Auftrag", default=None)
    if explicit_number is None and isinstance(raw_project, str):
        # The live day-list contract uses Auftrag for the visible number. An
        # explicitly empty value means that the entry has no project.
        explicit_number = raw_project
    if explicit_number is None:
        explicit_number = _value(nested, "Nummer", "Number", default=None)
    display = str(
        _value(entry, "AuftragText", "ProjectName", default="")
        or _value(nested, "Text", "Label", "Name", default="")
        or _value(entry, "Auftrag_Name_Mobile", default="")
        or (raw_project if isinstance(raw_project, str) else "")
        or ""
    ).strip()
    number = normalize_project_number(
        str(explicit_number) if explicit_number is not None else display
    )
    name = _clean_project_name(
        _value(
            entry,
            "Auftrag_Bezeichnung",
            "AuftragBezeichnung",
            "Auftrag_Bez",
            "Auftrag_Name",
            "ProjectDescription",
            default="",
        )
        or _value(nested, "Description", "Bezeichnung", default="")
        or ""
    )
    if not name and display:
        name = display.split(":", 1)[1].strip() if ":" in display else display
    return (recid or None, number, name)


def _extract_cost_type(entry: dict[str, Any]) -> tuple[str, str, str]:
    nested = _as_dict(_value(entry, "Kostenart", "CostType", default={}))
    key = str(
        _value(entry, "Kostenart_Key", "KostenartKey", "CostTypeKey", default="")
        or _value(nested, "Key", "Value", default="")
        or ""
    )
    display = str(
        _value(
            entry,
            "KostenartText",
            "Kostenart_Name",
            "Kostenart_Bezeichnung",
            "KostenartBezeichnung",
            "CostTypeName",
            default="",
        )
        or _value(nested, "Name", "Text", "Bezeichnung", default="")
        or (
            _value(entry, "Kostenart", default="")
            if isinstance(_value(entry, "Kostenart", default=""), str)
            else ""
        )
        or ""
    )
    code = str(_value(entry, "Kostenart_Code", "CostTypeCode", default="") or "")
    code = normalize_cost_type_code(code or display)
    return key, code, display or code


def _delete_guards_complete(payload: dict[str, Any]) -> bool:
    revision = _value(payload, "RevisionCount", "Revision")
    status = _value(payload, "Status", "StatusKey", "ZerfStatus")
    locked = _value(payload, "Gesperrt", "IsBookingLocked", "IsLocked", "Locked")
    read_only = _value(payload, "ReadOnlyMessage")
    valid_revision = (
        type(revision) is int and revision >= 0
        or isinstance(revision, str) and re.fullmatch(r"[0-9]+", revision.strip()) is not None
    )
    valid_lock = (
        type(locked) is bool
        or type(locked) is int and locked in {0, 1}
        or isinstance(locked, str)
        and locked.strip().casefold() in {"0", "1", "true", "false", "yes", "no", "ja", "nein"}
    )
    # Die produktive ZERF-Installation liefert ReadOnlyMessage bei offenen
    # Einträgen gar nicht. Fehlend/null heisst daher "kein Schreibschutz";
    # ein vorhandener Wert muss aber Text sein. Revision, Status und Sperre
    # bleiben Pflicht.
    valid_read_only = read_only is None or isinstance(read_only, str)
    return bool(
        valid_revision and isinstance(status, str) and status.strip()
        and valid_lock and valid_read_only
    )


def map_time_entry(payload: dict[str, Any], expected_day: str = "") -> RemoteTimeEntry:
    remote_id = _as_int(_value(payload, "Recid", "RecId"))
    if remote_id == 0:
        raise ApiContractError("ZERF-Zeiteintrag ohne Recid.")
    date_value = _value(payload, "Datum", "Date", default=expected_day)
    day = normalize_messerli_date(date_value, expected_day)
    raw_from = str(_value(payload, "Von", "From", default="") or "")
    raw_to = str(_value(payload, "Bis", "To", default="") or "")
    if not raw_from or not raw_to:
        raise ApiContractError("ZERF-Zeiteintrag ohne Von/Bis.")
    project_recid, project_number, project_name = _extract_project(payload)
    cost_key, cost_code, cost_name = _extract_cost_type(payload)
    return RemoteTimeEntry(
        remote_id=remote_id,
        revision=_as_int(_value(payload, "RevisionCount", "Revision", default=0)),
        date=day,
        start_time=parse_messerli_time(raw_from),
        end_time=parse_messerli_time(raw_to),
        project_recid=project_recid,
        project_number=project_number,
        cost_type_key=cost_key,
        cost_type_code=cost_code,
        comment=str(_value(payload, "Bemerkungen", "Bemerkung", "Comment", default="") or ""),
        status=str(
            _value(payload, "Status", "StatusKey", "ZerfStatus", default="") or ""
        ),
        locked=_as_bool(
            _value(
                payload,
                "Gesperrt",
                "IsBookingLocked",
                "IsLocked",
                "Locked",
                default=False,
            )
        ),
        read_only_message=str(_value(payload, "ReadOnlyMessage", default="") or ""),
        raw=dict(payload),
        project_name=project_name,
        cost_type_name=cost_name,
        delete_guards_complete=_delete_guards_complete(payload),
    )


def map_day_entries(payload: Any, expected_day: str) -> list[RemoteTimeEntry]:
    if not isinstance(payload, dict) or not isinstance(payload.get("Items"), list):
        raise ApiContractError("Tagesantwort enthält keine Items-Liste.")
    entries: list[RemoteTimeEntry] = []
    for raw in payload["Items"]:
        if not isinstance(raw, dict):
            raise ApiContractError("Tagesantwort enthält einen ungültigen Eintrag.")
        remote_id = _as_int(_value(raw, "Recid", "RecId"))
        if remote_id <= 0:
            continue
        entries.append(map_time_entry(raw, expected_day))
    return entries


def _candidate_lists(payload: Any, names: Iterable[str]) -> list[list[Any]]:
    wanted = {name.lower() for name in names}
    found: list[list[Any]] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            if str(key).lower() in wanted and isinstance(value, list):
                found.append(value)
            elif str(key).lower() in wanted and isinstance(value, dict):
                found.append([[item_key, item_value] for item_key, item_value in value.items()])
            found.extend(_candidate_lists(value, names))
    elif isinstance(payload, list):
        for value in payload:
            found.extend(_candidate_lists(value, names))
    return found


def extract_cost_types(payload: Any) -> list[RemoteCostType]:
    result: dict[str, RemoteCostType] = {}
    for candidate in _candidate_lists(
        payload,
        (
            "KostenartList",
            "Kostenarten",
            "InitalKostenarten",
            "InitialKostenarten",
            "CostTypes",
            "Items",
        ),
    ):
        for raw in candidate:
            try:
                item = map_cost_type(raw)
            except ApiContractError:
                continue
            result[item.key] = item
    return sorted(result.values(), key=lambda item: (item.code, item.key))


def extract_projects(payload: Any) -> list[RemoteProject]:
    result: dict[int, RemoteProject] = {}
    for candidate in _candidate_lists(
        payload, ("AuftragList", "Auftraege", "Projects", "Items")
    ):
        for raw in candidate:
            try:
                item = map_project(raw)
            except ApiContractError:
                continue
            result[item.recid] = item
    return sorted(result.values(), key=lambda item: (item.number, item.recid))


def map_day_context(payload: Any, expected_day: str) -> RemoteDayContext:
    if not isinstance(payload, dict):
        raise ApiContractError("Tageskonfiguration ist kein JSON-Objekt.")
    raw_format = _recursive_value(
        payload, "ZeitpunkteingabeFormat", "TimeInputFormat"
    )
    raw_duration_format = _recursive_value(
        payload, "ZeitdauereingabeFormat", "DurationInputFormat"
    )
    return RemoteDayContext(
        date=expected_day,
        projects=tuple(extract_projects(payload)),
        cost_types=tuple(extract_cost_types(payload)),
        time_input_format=_as_int(raw_format, default=0) or None,
        duration_input_format=_as_int(raw_duration_format, default=0) or None,
    )


def map_set_time_result(payload: Any) -> SetTimeResult:
    if not isinstance(payload, dict):
        raise ApiContractError("SetZeit-Antwort ist kein JSON-Objekt.")
    error = str(_value(payload, "ErrorMessage", default="") or "")
    remote_id = _as_int(_value(payload, "RecId", "Recid"))
    revision = _as_int(_value(payload, "RevisionCount", "Revision"))
    if not error and remote_id <= 0:
        raise ApiContractError("SetZeit-Antwort enthält keine RecId.")
    return SetTimeResult(remote_id=remote_id, revision=revision, error_message=error)


def _as_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value or "").strip().replace("'", "").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return default


def map_expense(payload: dict[str, Any], expected_day: str = "") -> RemoteExpense:
    """Spese aus GetSpesen (Detail) oder einer Zeile von Spesen/GetDayListSet."""
    remote_id = _as_int(_value(payload, "Recid", "RecId"))
    if remote_id <= 0:
        raise ApiContractError("ZERF-Spese ohne Recid.")
    raw_project = _value(payload, "Auftrag_Name", "Auftrag", default="") or ""
    project_name_full = _clean_project_name(raw_project)
    project_number = normalize_project_number(project_name_full)
    project_name = (
        project_name_full.split(":", 1)[1].strip() if ":" in project_name_full else ""
    )
    cost_name = str(_value(payload, "Kostenart_Name", default="") or "")
    project_recid = _value(payload, "Auftrag_Recid", "AuftragRecid", default=None)
    status = str(_value(payload, "ZerfStatus", "Status", default="") or "")
    return RemoteExpense(
        remote_id=remote_id,
        revision=_as_int(_value(payload, "RevisionCount", "Revision", default=0)),
        date=normalize_messerli_date(
            _value(payload, "Datum", default=expected_day), expected_day
        ),
        project_recid=_as_int(project_recid) if project_recid not in (None, "") else None,
        project_number=project_number,
        cost_type_key=str(_value(payload, "Kostenart_Key", default="") or ""),
        cost_type_code=normalize_cost_type_code(cost_name),
        quantity=_as_float(_value(payload, "Menge", default=0)),
        rate=_as_float(_value(payload, "Faktor", "Ansatz", default=0)),
        amount=_as_float(_value(payload, "Betrag", default=0)),
        comment=str(_value(payload, "Bemerkungen", "Bemerkung", default="") or ""),
        status=status,
        locked=_as_bool(_value(payload, "Gesperrt", "IsLocked", default=False)),
        raw=dict(payload),
        project_name=project_name,
        cost_type_name=cost_name,
    )
