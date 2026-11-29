from dataclasses import replace

import pytest
from PySide6.QtCore import QCoreApplication

from app.integrations.messerli_web.client import MesserliWebConfig
from app.integrations.messerli_web.models import (
    ConnectionStatus,
    RemoteDayContext,
    RemoteTimeEntry,
)
from app.models.sync import DayInspectionResult, DeleteExecutionResult, SyncPlan
from app.ui.sync_workers import SyncDeleteWorker, SyncPlanWorker
from app.integrations.messerli_web.mapper import map_time_entry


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
        self.deleted_ids = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def login(self, username, password):
        return ConnectionStatus(True, "strict", True, True, username)

    def get_day(self, day):
        return list(self.entries)

    def get_day_context(self, day):
        return RemoteDayContext(day, time_input_format=2, duration_input_format=2)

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

    def delete_time(self, remote_id, day):
        self.deleted_ids.append(remote_id)
        self.entries = [
            entry for entry in self.entries if entry.remote_id != remote_id
        ]


def test_delete_preview_worker_loads_fresh_revision_details(tmp_path, monkeypatch) -> None:
    QCoreApplication.instance() or QCoreApplication([])
    gateway = FakeGateway()
    monkeypatch.setattr(
        "app.ui.sync_workers.MesserliWebGateway", lambda config: gateway
    )
    completed = []
    worker = SyncPlanWorker(
        MesserliWebConfig("https://webapp.rebsamen.net", "strict"),
        "tester",
        "secret",
        "2026-09-02",
        [],
        tmp_path,
        prepare_delete=True,
    )
    worker.completed.connect(completed.append)

    worker.run()

    assert len(completed) == 1
    assert completed[0].remote_entries[0].revision == 7
    assert worker.password == ""


def test_delete_worker_reloads_day_and_rebuilds_plan(tmp_path, monkeypatch) -> None:
    QCoreApplication.instance() or QCoreApplication([])
    gateway = FakeGateway()
    detailed = gateway.get_time_entry(42)
    inspection = DayInspectionResult(
        "2026-09-02",
        (detailed,),
        RemoteDayContext("2026-09-02", time_input_format=2, duration_input_format=2),
        SyncPlan("2026-09-02", (), "preview"),
    )
    monkeypatch.setattr(
        "app.ui.sync_workers.MesserliWebGateway", lambda config: gateway
    )
    completed = []
    worker = SyncDeleteWorker(
        MesserliWebConfig("https://webapp.rebsamen.net", "strict"),
        "tester",
        "secret",
        inspection,
        {42},
        [],
        tmp_path,
    )
    worker.completed.connect(completed.append)

    worker.run()

    assert gateway.deleted_ids == [42]
    assert len(completed) == 1
    result = completed[0]
    assert isinstance(result, DeleteExecutionResult)
    assert result.deletion.items[0].success
    assert result.inspection is not None
    assert result.inspection.remote_entries == ()
    assert result.inspection.sync_plan.actions == ()
    assert worker.password == ""


@pytest.mark.parametrize("incomplete", [False, True])
def test_delete_preview_keeps_day_protection_and_blocks_missing_detail_guards(tmp_path, monkeypatch, incomplete):
    QCoreApplication.instance() or QCoreApplication([])
    gateway = FakeGateway()
    gateway.entries = [replace(gateway.entries[0], locked=True)]
    if incomplete:
        detail = map_time_entry({
            "Recid": 42, "Datum": "2026-09-02", "Von": "08.00", "Bis": "09.00",
        })
    else:
        detail = replace(gateway.get_time_entry(42), locked=False)
    monkeypatch.setattr(gateway, "get_time_entry", lambda remote_id: detail)
    monkeypatch.setattr("app.ui.sync_workers.MesserliWebGateway", lambda config: gateway)
    completed = []
    worker = SyncPlanWorker(
        MesserliWebConfig("https://webapp.rebsamen.net", "strict"),
        "tester", "secret", "2026-09-02", [], tmp_path, prepare_delete=True,
    )
    worker.completed.connect(completed.append)
    worker.run()
    assert len(completed) == 1
    assert completed[0].remote_entries[0].locked
    assert completed[0].remote_entries[0].read_only_message
    assert gateway.deleted_ids == []
