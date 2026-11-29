"""Rein lesende Diagnose: Wie speichert die ZERF-Webapp Spesen (z.B. Mittagsspesen)?

Aufruf (aus dem Repo-Ordner):
    python tools/spesen_probe.py [Tag YYYY-MM-DD ...]

Das Skript
- meldet sich mit Benutzer/Passwort aus den Helper-Einstellungen bzw. dem
  Windows Credential Manager an (das Passwort wird nie ausgegeben),
- liest die ZERF-Startseite und die JavaScript-Dateien und sucht Stellen zu
  Spesen,
- liest für die angegebenen Tage (Standard: die letzten 30 Tage) Tagesliste,
  Tageskonfiguration und die Pausen-Einträge und sammelt alle Felder, die mit
  Spesen zu tun haben.

Es werden ausschliesslich Lese-Abfragen gesendet (GET bzw. das lesende
GetDayEditSet). Das Ergebnis landet als JSON unter
%LOCALAPPDATA%\\MesserliHelper\\diagnose\\.
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.integrations.messerli_web.client import (  # noqa: E402
    MesserliWebConfig,
    MesserliWebGateway,
)
from app.services.credential_service import CredentialService  # noqa: E402
from app.storage.json_store import JsonStorage  # noqa: E402
from app.utils.paths import get_default_data_dir  # noqa: E402

TERMS = re.compile(r"spese|spesen|ansatz|anzahl|expense", re.IGNORECASE)
ROUTE = re.compile(r"[\"'/]([A-Za-z]*Spes[A-Za-z]*)[\"'/(]")


def js_excerpts(text: str, limit: int = 80) -> list[str]:
    result: list[str] = []
    for match in TERMS.finditer(text):
        start = max(0, match.start() - 260)
        end = min(len(text), match.end() + 360)
        snippet = " ".join(text[start:end].split())
        if snippet not in result:
            result.append(snippet)
        if len(result) >= limit:
            break
    return result


def matching_fields(value: Any, path: str = "") -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}" if path else str(key)
            if TERMS.search(str(key)):
                found.append({"feld": child, "wert": item})
            found.extend(matching_fields(item, child))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            if isinstance(item, (dict, list)):
                found.extend(matching_fields(item, f"{path}[{index}]"))
            elif isinstance(item, str) and TERMS.search(item):
                found.append({"feld": f"{path}[{index}]", "wert": item})
    elif isinstance(value, str) and TERMS.search(value) and path:
        found.append({"feld": path, "wert": value[:300]})
    return found


def main(argv: list[str]) -> int:
    data_dir = get_default_data_dir()
    days = argv or [
        (date.today() - timedelta(days=offset)).isoformat()
        for offset in range(0, 31)
        if (date.today() - timedelta(days=offset)).weekday() < 5
    ]
    preferences = JsonStorage(data_dir).load_preferences()
    password = CredentialService().get_password(preferences.web_username) or ""
    if not password:
        raise SystemExit("Kein Passwort im Windows Credential Manager gespeichert.")
    config = MesserliWebConfig(
        preferences.web_base_url,
        preferences.certificate_mode,
        preferences.certificate_fingerprint,
    )
    report: dict[str, Any] = {"erstellt": datetime.now().isoformat(), "tage": {}}
    try:
        with MesserliWebGateway(config) as gateway:
            gateway.login(preferences.web_username, password)
            page = gateway.request("GET", "/Zeit", follow_redirects=True)
            resources = [(urlsplit(page.url).path, page.text)]
            for source in re.findall(
                r"<script[^>]+src=[\"']([^\"']+)[\"']", page.text, re.IGNORECASE
            ):
                url = urljoin(page.url, source)
                if urlsplit(url).netloc.casefold() != urlsplit(page.url).netloc.casefold():
                    continue
                response = gateway.request("GET", url, follow_redirects=True)
                if response.ok:
                    resources.append((urlsplit(url).path, response.text))
            report["javascript"] = [
                {
                    "datei": path,
                    "routen": sorted(set(ROUTE.findall(text))),
                    "spesen_urls": sorted(set(re.findall(r"/Spesen/[A-Za-z]+", text))),
                    "stellen": js_excerpts(text),
                }
                for path, text in resources
                if TERMS.search(text)
            ]
            # Vollständiger Code der Spesen-Seiten (Speichern/Löschen-Aufrufe).
            for path, text in resources:
                for marker in ("function SpesenEditPage", "function SpesenIndexPage"):
                    start = text.find(marker)
                    if start >= 0:
                        report.setdefault("spesen_code", {})[marker] = text[start : start + 9000]
            # Spesen-Daten der angegebenen Tage (nur lesend).
            spesen: dict[str, Any] = {}
            for day in days[:5]:
                entry: dict[str, Any] = {}
                # Wie bei den Zeiten liegt der Spesen-Controller im Bereich "Zeit".
                def read(label: str, method: str, path: str, **kwargs: Any) -> Any:
                    try:
                        value = gateway._json_request(method, path, **kwargs)
                    except Exception as exc:
                        entry.setdefault("fehler", {})[label] = str(exc)
                        return None
                    entry[label] = value
                    return value

                listing = read(
                    "tagesliste", "GET", "/Zeit/Spesen/GetDayListSet", params={"Datum": day}
                )
                read("tageskonfiguration", "POST", "/Zeit/Spesen/GetDayEditSet", data={"Datum": day})
                read(
                    "auftraege_spesen",
                    "GET",
                    "/Zeit/Auftrag/GetAuftraegeByDatum",
                    params={"datum": day, "kostenartType": 2},
                )
                details = []
                recids = []
                if isinstance(listing, dict):
                    items = listing.get("Items") or []
                elif isinstance(listing, list):
                    items = listing
                else:
                    items = []
                for item in items:
                    recid = item.get("Recid") if isinstance(item, dict) else None
                    if recid:
                        recids.append(recid)
                for recid in recids:
                    try:
                        detail = gateway._json_request("GET", f"/Zeit/Spesen/GetSpesen/{recid}")
                    except Exception as exc:
                        detail = {"fehler": str(exc), "recid": recid}
                    details.append(detail)
                    auftrag = detail.get("Auftrag_Recid") if isinstance(detail, dict) else None
                    if auftrag is not None:
                        read(
                            f"auftrag_details_{auftrag}",
                            "GET",
                            "/Zeit/Auftrag/GetDetailsByAuftrag",
                            params={"recidAuftrag": auftrag, "Datum": day, "kostenartType": 2},
                        )
                entry["details"] = details
                spesen[day] = entry
            report["spesen_daten"] = spesen
            for day in days:
                entry: dict[str, Any] = {}
                try:
                    listing = gateway._json_request(
                        "GET", "/Zeit/Zeit/GetDayListSet", params={"Datum": day}
                    )
                    edit_set = gateway._json_request(
                        "POST", "/Zeit/Zeit/GetDayEditSet", data={"Datum": day}
                    )
                    entry["tagesliste"] = matching_fields(listing)
                    entry["tageskonfiguration"] = matching_fields(edit_set)
                    details = []
                    for item in (listing or {}).get("Items", []) or []:
                        recid = item.get("Recid")
                        kostenart = str(item.get("Kostenart_Name") or "")
                        if not recid or not kostenart.strip().upper().startswith("P"):
                            continue
                        detail = gateway._json_request("GET", f"/Zeit/Zeit/GetZeit/{recid}")
                        details.append(
                            {
                                "recid": recid,
                                "von": item.get("Von"),
                                "bis": item.get("Bis"),
                                "felder": sorted(detail.keys()) if isinstance(detail, dict) else [],
                                "spesenfelder": matching_fields(detail),
                            }
                        )
                    entry["pausen"] = details
                except Exception as exc:  # Diagnose soll weiterlaufen
                    entry["fehler"] = str(exc)
                report["tage"][day] = entry
    finally:
        password = ""

    target_dir = data_dir / "diagnose"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"spesen_probe_{datetime.now():%Y%m%d_%H%M%S}.json"
    target.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    print(f"Diagnose gespeichert: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
