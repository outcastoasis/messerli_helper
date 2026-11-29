from PySide6.QtCore import QCoreApplication

from app.integrations.messerli_web.client import MesserliWebConfig
from app.integrations.messerli_web.models import (
    ConnectionStatus,
    RemoteDayContext,
    RemoteProject,
    RemoteTimeEntry,
)
from app.services.day_replace_service import ReplacePreview
from app.services.project_catalog_service import ProjectCatalog, ProjectCatalogStore
from app.ui.sync_workers import ProjectCatalogWorker, ReplacePreviewWorker, SyncPlanWorker

CONFIG = MesserliWebConfig("https://zerf.example.test", "strict")


class FakeGateway:
    def __init__(self) -> None:
        self.entries = [
            RemoteTimeEntry(
                42,
                0,
                "2026-09-02",
                "08:00",
                "09:00",
                project_number="0.31",
                cost_type_code="30.07",
                comment="IBN",
                status="offen",
            )
        ]
        self.logins = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def login(self, username, password):
        self.logins.append(username)
        return ConnectionStatus(True, "strict", True, True, username)

    def get_day(self, day):
        return list(self.entries)

    def get_day_context(self, day):
        return RemoteDayContext(day, time_input_format=2, duration_input_format=2)

    def get_projects(self, day):
        return [RemoteProject(8, "0.31", "Büro")]

    def search_projects(self, day, search_text="", **kwargs):
        self.searches = getattr(self, "searches", []) + [search_text]
        return [RemoteProject(7, "25344", "25344: Neubau")]

    def get_time_entry(self, remote_id):
        entry = next(item for item in self.entries if item.remote_id == remote_id)
        return RemoteTimeEntry(
            entry.remote_id,
            7,
            entry.date,
            entry.start_time,
            entry.end_time,
            project_number=entry.project_number,
            cost_type_code=entry.cost_type_code,
            comment=entry.comment,
            status=entry.status,
            delete_guards_complete=True,
        )


def test_plan_worker_reads_revision_details_and_forgets_password(tmp_path, monkeypatch) -> None:
    QCoreApplication.instance() or QCoreApplication([])
    gateway = FakeGateway()
    monkeypatch.setattr("app.ui.sync_workers.MesserliWebGateway", lambda config: gateway)
    completed = []
    worker = SyncPlanWorker(CONFIG, "tester", "secret", "2026-09-02", [], tmp_path)
    worker.completed.connect(completed.append)

    worker.run()

    assert len(completed) == 1
    assert completed[0].inspection.remote_entries[0].revision == 7
    assert completed[0].expense_actions == ()  # Haken nicht gesetzt -> Spesen unberührt
    assert worker.password == ""


def test_replace_preview_worker_only_reads(tmp_path, monkeypatch) -> None:
    QCoreApplication.instance() or QCoreApplication([])
    gateway = FakeGateway()
    monkeypatch.setattr("app.ui.sync_workers.MesserliWebGateway", lambda config: gateway)
    completed = []
    failed = []
    worker = ReplacePreviewWorker(CONFIG, "tester", "secret", "2026-09-02", [], tmp_path)
    worker.completed.connect(completed.append)
    worker.failed.connect(failed.append)

    worker.run()

    assert failed == []
    assert isinstance(completed[0], ReplacePreview)
    assert [entry.remote_id for entry in completed[0].deletes] == [42]
    assert not (tmp_path / "zerf-sicherungen").exists()
    assert worker.password == ""


def test_project_catalog_worker_collects_and_saves(tmp_path, monkeypatch) -> None:
    QCoreApplication.instance() or QCoreApplication([])
    gateway = FakeGateway()
    monkeypatch.setattr("app.ui.sync_workers.MesserliWebGateway", lambda config: gateway)
    completed = []
    progress = []
    worker = ProjectCatalogWorker(CONFIG, "tester", "secret", "2026-09-02", tmp_path)
    worker.completed.connect(completed.append)
    worker.progress.connect(progress.append)

    worker.run()

    catalog = completed[0]
    assert isinstance(catalog, ProjectCatalog) and catalog.complete
    assert [project.number for project in catalog.projects] == ["25344"]
    assert progress and "Projekte gefunden" in progress[-1]
    assert ProjectCatalogStore(tmp_path).load().projects == catalog.projects
    assert gateway.logins == ["tester"]
    assert worker.password == ""
