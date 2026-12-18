from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.integrations.messerli_web.client import (
    MesserliWebConfig,
    MesserliWebGateway,
)
from app.integrations.messerli_web.mapper import (
    extract_cost_types,
    extract_projects,
    map_day_context,
    map_day_entries,
    normalize_project_number,
)
from app.services.credential_service import CredentialService
from app.storage.json_store import JsonStorage


def shape(value: Any, depth: int = 0) -> Any:
    if depth >= 5:
        return type(value).__name__
    if isinstance(value, dict):
        return {str(key): shape(item, depth + 1) for key, item in value.items()}
    if isinstance(value, list):
        return {
            "_type": "list",
            "_count": len(value),
            "_item": shape(value[0], depth + 1) if value else None,
        }
    return type(value).__name__


def format_values(payload: Any) -> dict[str, Any]:
    wanted = {
        "zeitpunkteingabeformat": "ZeitpunkteingabeFormat",
        "zeitdauereingabeformat": "ZeitdauereingabeFormat",
    }
    result: dict[str, Any] = {}

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                normalized = str(key).casefold()
                if normalized in wanted and isinstance(item, (int, float, str, bool)):
                    result[wanted[normalized]] = item
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(payload)
    return result


def main(data_dir: Path) -> int:
    preferences = JsonStorage(data_dir).load_preferences()
    password = CredentialService().get_password(preferences.web_username) or ""
    if not password:
        raise RuntimeError("Kein Passwort im Windows Credential Manager.")

    output: dict[str, Any] = {"days": {}}
    config = MesserliWebConfig(
        preferences.web_base_url,
        preferences.certificate_mode,
        preferences.certificate_fingerprint,
    )
    try:
        with MesserliWebGateway(config) as gateway:
            status = gateway.login(preferences.web_username, password)
            output["connection"] = {
                "reachable": status.reachable,
                "authenticated": status.authenticated,
                "certificate_mode": status.certificate_mode,
                "certificate_verified": status.certificate_verified,
            }
            for day in ("2026-09-02", "2026-09-03"):
                day_payload = gateway._json_request(
                    "GET", "/Zeit/Zeit/GetDayListSet", params={"Datum": day}
                )
                context_payload = gateway._json_request(
                    "POST", "/Zeit/Zeit/GetDayEditSet", data={"Datum": day}
                )
                project_payload = gateway._json_request(
                    "GET",
                    "/Zeit/Auftrag/GetAuftraegeByDatum",
                    params={"datum": day, "kostenartType": 1},
                )
                search_payload = gateway._json_request(
                    "GET",
                    "/Zeit/Auftrag/SearchAuftrag",
                    params={
                        "searchString": "0.31",
                        "Datum": day,
                        "pageIndex": 0,
                    },
                )
                projects = {
                    item.recid: item
                    for payload in (context_payload, project_payload, search_payload)
                    for item in extract_projects(payload)
                }
                matches = [
                    item
                    for item in projects.values()
                    if normalize_project_number(item.number).casefold() == "0.31"
                ]
                details_payload: Any = {}
                if len(matches) == 1:
                    details_payload = gateway._json_request(
                        "GET",
                        "/Zeit/Auftrag/GetDetailsByAuftrag",
                        params={
                            "recidAuftrag": matches[0].recid,
                            "Datum": day,
                            "kostenartType": 1,
                        },
                    )

                entries = map_day_entries(day_payload, day)
                time_format_payload = gateway._json_request(
                    "GET", "/Zeit/Zeit/GetTimeFormat"
                )
                context = map_day_context(
                    {
                        "DayEditSet": context_payload,
                        "TimeFormat": time_format_payload,
                    },
                    day,
                )
                general_cost_types = extract_cost_types(context_payload)
                project_cost_types = extract_cost_types(details_payload)
                output["days"][day] = {
                    "entry_count": len(entries),
                    "entries": [
                        {
                            "from": entry.start_time,
                            "to": entry.end_time,
                            "project_present": bool(entry.project_number),
                            "project_is_0_31": entry.project_number == "0.31",
                            "cost_type_code": entry.cost_type_code,
                            "comment_present": bool(entry.comment),
                            "comment_length": len(entry.comment),
                            "status": entry.status,
                            "locked": entry.locked,
                            "read_only": bool(entry.read_only_message),
                        }
                        for entry in entries
                    ],
                    "formats": format_values(time_format_payload),
                    "mapped_formats": {
                        "time": context.time_input_format,
                        "duration": context.duration_input_format,
                    },
                    "project_0_31_matches": len(matches),
                    "general_cost_codes": sorted(
                        item.code for item in general_cost_types
                    ),
                    "project_cost_codes": sorted(
                        item.code for item in project_cost_types
                    ),
                    "shapes": {
                        "day": shape(day_payload),
                        "context": shape(context_payload),
                        "projects": shape(project_payload),
                        "search": shape(search_payload),
                        "details": shape(details_payload),
                    },
                }
    finally:
        password = ""

    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
