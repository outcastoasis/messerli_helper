"""Lokal gespeicherte Liste aller in ZERF buchbaren Aufträge.

ZERF bietet keine Liste «alle Aufträge», nur eine seitenweise Suche. Ohne
Suchbegriff liefert sie nur die zuletzt verwendeten Aufträge. Deshalb wird
nacheinander mit jeder Ziffer gesucht (jede Auftragsnummer enthält Ziffern)
und das Ergebnis zusammengeführt. Die Liste wird lokal gespeichert und nur auf
Knopfdruck aktualisiert.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from app.integrations.messerli_web.models import RemoteProject

logger = logging.getLogger(__name__)

CATALOG_FILE_NAME = "zerf_projekte.json"
DIGIT_TERMS = tuple("0123456789")
TWO_DIGIT_TERMS = tuple(f"{first}{second}" for first in "0123456789" for second in "0123456789")
MAX_PAGES_PER_TERM = 400

ProgressCallback = Callable[[str, int, int], None]  # Suchbegriff, Seite, Anzahl gefunden


@dataclass(frozen=True, slots=True)
class ProjectCatalog:
    loaded_at: str
    day: str
    projects: tuple[RemoteProject, ...] = field(default_factory=tuple)
    complete: bool = True

    def loaded_at_text(self) -> str:
        try:
            return datetime.fromisoformat(self.loaded_at).strftime("%d.%m.%Y %H:%M")
        except ValueError:
            return self.loaded_at


class ProjectCatalogStore:
    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / CATALOG_FILE_NAME

    def load(self) -> ProjectCatalog | None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        projects = []
        for item in payload.get("projects") or []:
            if not isinstance(item, dict):
                continue
            try:
                projects.append(
                    RemoteProject(
                        recid=int(item["recid"]),
                        number=str(item["number"]),
                        name=str(item.get("name") or ""),
                        customer=str(item.get("customer") or ""),
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        return ProjectCatalog(
            loaded_at=str(payload.get("loaded_at") or ""),
            day=str(payload.get("day") or ""),
            projects=tuple(projects),
            complete=bool(payload.get("complete", True)),
        )

    def save(self, catalog: ProjectCatalog) -> None:
        payload: dict[str, Any] = {
            "loaded_at": catalog.loaded_at,
            "day": catalog.day,
            "complete": catalog.complete,
            "projects": [
                {
                    "recid": project.recid,
                    "number": project.number,
                    "name": project.name,
                    "customer": project.customer,
                }
                for project in catalog.projects
            ],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        temporary.replace(self.path)


def collect_project_catalog(
    gateway: Any,
    day: str,
    *,
    progress: ProgressCallback | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> ProjectCatalog:
    """Alle per Suche erreichbaren Aufträge eines Stichtags sammeln."""

    def cancelled() -> bool:
        return bool(should_cancel and should_cancel())

    found: dict[int, RemoteProject] = {}

    def search(term: str) -> None:
        results = gateway.search_projects(
            day,
            term,
            max_pages=MAX_PAGES_PER_TERM,
            on_page=(
                (lambda page, _count: progress(term, page, len(found)))
                if progress is not None
                else None
            ),
            should_cancel=should_cancel,
        )
        found.update({project.recid: project for project in results})
        if progress is not None:
            progress(term, 0, len(found))

    search("")  # zuletzt verwendete Aufträge
    recent = len(found)
    for term in DIGIT_TERMS:
        if cancelled():
            break
        search(term)
    if not cancelled() and len(found) <= recent:
        # ZERF verlangt evtl. längere Suchbegriffe -> zweistellig nachsuchen.
        logger.info("Project catalog: single digits found nothing new, using two digits")
        for term in TWO_DIGIT_TERMS:
            if cancelled():
                break
            search(term)
    complete = not cancelled()
    logger.info(
        "Project catalog collected day=%s projects=%s complete=%s", day, len(found), complete
    )
    return ProjectCatalog(
        loaded_at=datetime.now().isoformat(timespec="seconds"),
        day=day,
        projects=tuple(
            sorted(found.values(), key=lambda item: (item.number.casefold(), item.recid))
        ),
        complete=complete,
    )
