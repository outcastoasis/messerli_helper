from __future__ import annotations

from PySide6.QtWidgets import QApplication

from app.integrations.messerli_web.mapper import extract_projects
from app.integrations.messerli_web.models import RemoteProject
from app.models.project_template import ProjectTemplate
from app.services.project_catalog_service import (
    ProjectCatalog,
    ProjectCatalogStore,
    collect_project_catalog,
)
from app.ui.template_manager_dialog import TemplateManagerDialog

DAY = "2026-11-23"


def project(recid, number, name="", customer=""):
    return RemoteProject(recid, number, name, customer)


ALL = [project(i, f"2{i:04d}", f"Projekt {i}", "Kanton Luzern" if i % 2 else "Spital") for i in range(1, 80)]


class SearchGateway:
    """Simuliert SearchAuftrag: leer = 10 zuletzt verwendete, sonst «enthält»."""

    def __init__(self, *, min_length=1):
        self.min_length = min_length
        self.terms = []

    def search_projects(self, day, term, *, max_pages=20, on_page=None, should_cancel=None):
        self.terms.append(term)
        if not term:
            return ALL[:10]
        if len(term) < self.min_length:
            return []
        hits = [p for p in ALL if term in p.number or term in p.name]
        for page in range(0, len(hits), 30):
            if on_page:
                on_page(page // 30 + 1, page + 30)
        return hits


def test_digit_search_collects_all_projects() -> None:
    progress = []
    catalog = collect_project_catalog(
        SearchGateway(), DAY, progress=lambda term, page, count: progress.append((term, count))
    )
    assert catalog.complete
    assert len(catalog.projects) == len(ALL)
    assert catalog.projects == tuple(sorted(ALL, key=lambda p: (p.number, p.recid)))
    assert progress[-1][1] == len(ALL)


def test_falls_back_to_two_digit_terms_when_single_digits_find_nothing() -> None:
    gateway = SearchGateway(min_length=2)
    catalog = collect_project_catalog(gateway, DAY)
    assert len(catalog.projects) == len(ALL)
    assert "00" in gateway.terms and "99" in gateway.terms


def test_cancel_marks_catalog_incomplete() -> None:
    gateway = SearchGateway()
    catalog = collect_project_catalog(gateway, DAY, should_cancel=lambda: len(gateway.terms) >= 3)
    assert not catalog.complete


def test_store_round_trip(tmp_path) -> None:
    store = ProjectCatalogStore(tmp_path)
    assert store.load() is None
    catalog = ProjectCatalog("2026-11-25T08:15:00", DAY, (project(1, "25308", "Museum", "Kanton BS"),))
    store.save(catalog)
    loaded = store.load()
    assert loaded == catalog
    assert loaded.loaded_at_text() == "25.11.2026 08:15"


def test_customer_is_read_from_zerf_search_result() -> None:
    payload = {"Auftraege": {"Items": [{"Recid": 8146, "Name": "24327.088: Lueg Sursee | Service", "Kunde": "Lueg AG", "IsAvailable": True}]}}
    [item] = extract_projects(payload)
    assert (item.number, item.customer) == ("24327.088", "Lueg AG")


def test_dialog_shows_saved_catalog_and_filters_locally(tmp_path) -> None:
    QApplication.instance() or QApplication([])
    store = ProjectCatalogStore(tmp_path)
    store.save(ProjectCatalog("2026-11-25T08:15:00", DAY, tuple(ALL)))
    dialog = TemplateManagerDialog(
        [ProjectTemplate(project_number="20001")],
        web_configured=True,
        project_worker_factory=lambda parent: None,
        projects_day=DAY,
        catalog_store=store,
    )

    def visible():
        return [row for row in range(dialog.zerf_table.rowCount()) if not dialog.zerf_table.isRowHidden(row)]

    assert dialog.zerf_table.rowCount() == len(ALL)
    assert "Stand 25.11.2026 08:15" in dialog.zerf_status_label.text()
    dialog.project_filter_edit.setText("luzern 2000")
    assert [dialog.zerf_table.item(r, 0).text() for r in visible()] == ["20001", "20003", "20005", "20007", "20009"]
    dialog.only_new_checkbox.setChecked(True)
    assert "20001" not in [dialog.zerf_table.item(r, 0).text() for r in visible()]
    assert "von" in dialog.zerf_status_label.text()
