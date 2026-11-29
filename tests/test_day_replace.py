from __future__ import annotations

import json
from dataclasses import replace

import pytest

from app.integrations.messerli_web.models import (
    ConnectionStatus,
    RemoteCostType,
    RemoteDayContext,
    RemoteProject,
    RemoteTimeEntry,
    SetTimeResult,
)
from app.models.time_block import TimeBlock
from app.services.day_replace_service import (
    DayReplaceError,
    DayReplaceService,
    RevisionAwareGateway,
)
from app.services.sync_service import SyncService
from app.services.sync_state_service import SyncStateService

DAY = "2026-09-07"


def _time(text: str) -> str:
    hour, suffix = text.split(".")
    return f"{hour}:{ {'00': '00', '25': '15', '50': '30', '75': '45'}[suffix] }".replace(" ", "")


class FakeGateway:
    """Minimale ZERF-Attrappe: Tagesliste, Details, Schreiben, Löschen."""

    def __init__(self, entries=None) -> None:
        self.entries = list(entries or [])
        self.posts: list[dict] = []
        self.deleted_ids: list[int] = []
        self.projects = {"12345": RemoteProject(77, "12345", "Test")}
        self.cost_types = [
            RemoteCostType("dynamic-30-06", "30.06", "30.06 : RTS | Ing. Programmierung"),
            RemoteCostType("dynamic-p", "P", "P : Pause"),
        ]

    def login(self, username, password):
        return ConnectionStatus(True, "strict", True, True, username)

    def get_day(self, day):
        return [item for item in self.entries if item.date == day]

    def get_time_entry(self, remote_id):
        return next(item for item in self.entries if item.remote_id == remote_id)

    def get_day_context(self, day):
        return RemoteDayContext(day, tuple(self.projects.values()), tuple(self.cost_types), 2, 2)

    def get_projects(self, day):
        return list(self.projects.values())

    def resolve_project(self, day, project_number):
        return self.projects[project_number]

    def get_cost_types(self, day, project_recid):
        return self.cost_types

    def set_time(self, payload):
        self.posts.append(payload)
        remote_id = payload["Recid"] or (
            max([item.remote_id for item in self.entries] + [100]) + 1
        )
        current = next((item for item in self.entries if item.remote_id == remote_id), None)
        revision = (current.revision + 1) if current else 1
        entry = RemoteTimeEntry(
            remote_id,
            revision,
            payload["Datum"],
            _time(payload["Von"]),
            _time(payload["Bis"]),
            payload["Auftrag_Recid"] or None,
            "12345" if payload["Auftrag_Recid"] else "",
            payload["Kostenart_Key"],
            "30.06" if payload["Kostenart_Key"] == "dynamic-30-06" else "P",
            payload["Bemerkungen"],
            "STATUS_OFFEN",
            raw={"RevisionCount": revision},
            delete_guards_complete=True,
        )
        self.entries = [item for item in self.entries if item.remote_id != remote_id]
        self.entries.append(entry)
        return SetTimeResult(remote_id, revision)

    def delete_time(self, remote_id, day):
        self.deleted_ids.append(remote_id)
        self.entries = [item for item in self.entries if item.remote_id != remote_id]


def remote(remote_id, start, end, comment, *, code="30.06", locked=False, project=True):
    return RemoteTimeEntry(
        remote_id,
        3,
        DAY,
        start,
        end,
        77 if project else None,
        "12345" if project else "",
        "dynamic-30-06" if code == "30.06" else "dynamic-p",
        code,
        comment,
        "STATUS_OFFEN",
        locked,
        "Monat abgeschlossen" if locked else "",
        raw={"RevisionCount": 3},
        delete_guards_complete=True,
    )


def work(block_id, start, end, comment) -> TimeBlock:
    return TimeBlock(
        id=block_id,
        date=DAY,
        start_time=start,
        end_time=end,
        project_number="12345",
        cost_type_code="30.06",
        comment=comment,
        remark="Ing. Programmierung",
    )


def make_service(gateway, tmp_path) -> DayReplaceService:
    return DayReplaceService(
        SyncService(gateway, SyncStateService(tmp_path)), tmp_path / "zerf-sicherungen"
    )


def test_replace_day_keeps_updates_creates_and_deletes_until_zerf_matches(tmp_path) -> None:
    gateway = FakeGateway(
        [
            remote(201, "08:00", "09:00", "Programmierung"),  # identisch -> bleibt
            remote(202, "09:00", "10:00", "Alter Text"),  # gleiche Zeit -> überschreiben
            remote(203, "10:00", "11:00", "Fremd"),  # nicht im Helper -> löschen
            remote(204, "06:00", "07:00", "Gesperrt", locked=True),  # gesperrt -> bleibt
        ]
    )
    blocks = [
        work("a", "08:00", "09:00", "Programmierung"),
        work("b", "09:00", "10:00", "Neuer Text"),
        work("c", "13:00", "14:00", "Nachmittag"),
    ]
    local_before = [block.to_dict() for block in blocks]
    service = make_service(gateway, tmp_path)

    preview = service.preview(DAY, blocks)
    kinds = {action.local_block_id: action.kind for action in preview.plan.actions}
    assert kinds == {"a": "already_present", "b": "update", "c": "create"}
    assert [entry.remote_id for entry in preview.deletes] == [203]
    assert [entry.remote_id for entry in preview.kept_protected] == [204]
    assert preview.can_execute

    result = service.execute(preview, blocks)

    assert result.verified, result
    assert gateway.deleted_ids == [203]
    assert [post["Recid"] for post in gateway.posts] == [202, 0]
    remaining = sorted((e.start_time, e.comment) for e in gateway.get_day(DAY))
    assert remaining == [
        ("06:00", "Gesperrt"),
        ("08:00", "Programmierung"),
        ("09:00", "Neuer Text"),
        ("13:00", "Nachmittag"),
    ]
    # Lokale Helper-Daten bleiben unverändert.
    assert [block.to_dict() for block in blocks] == local_before
    backup = json.loads(open(result.backup_path, encoding="utf-8").read())
    assert {item["recid"] for item in backup["bestand_zerf"]} == {201, 202, 203, 204}


def test_replace_day_refuses_when_block_overlaps_locked_entry(tmp_path) -> None:
    gateway = FakeGateway([remote(204, "08:00", "09:00", "Gesperrt", locked=True)])
    blocks = [work("a", "08:00", "09:00", "Anders")]
    service = make_service(gateway, tmp_path)

    preview = service.preview(DAY, blocks)

    assert [action.kind for action in preview.plan.actions] == ["protected"]
    assert not preview.can_execute
    with pytest.raises(DayReplaceError):
        service.execute(preview, blocks)
    assert gateway.posts == [] and gateway.deleted_ids == []


def test_replace_day_writes_nothing_when_zerf_changed_after_preview(tmp_path) -> None:
    gateway = FakeGateway([remote(203, "10:00", "11:00", "Fremd")])
    blocks = [work("a", "08:00", "09:00", "Programmierung")]
    service = make_service(gateway, tmp_path)
    preview = service.preview(DAY, blocks)

    gateway.entries.append(remote(205, "15:00", "16:00", "Neu von Hand"))

    with pytest.raises(DayReplaceError, match="seit der Vorschau"):
        service.execute(preview, blocks)
    assert gateway.posts == [] and gateway.deleted_ids == []


def test_replace_day_with_nothing_to_do_cannot_execute(tmp_path) -> None:
    gateway = FakeGateway([remote(201, "08:00", "09:00", "Programmierung")])
    blocks = [work("a", "08:00", "09:00", "Programmierung")]

    preview = make_service(gateway, tmp_path).preview(DAY, blocks)

    assert not preview.has_changes
    assert not preview.can_execute


def test_empty_helper_day_deletes_all_open_zerf_entries_but_keeps_locked(tmp_path) -> None:
    gateway = FakeGateway(
        [
            remote(201, "08:00", "09:00", "Offen"),
            remote(202, "12:00", "13:00", "Mittag", code="P", project=False),
            remote(204, "06:00", "07:00", "Gesperrt", locked=True),
        ]
    )
    service = make_service(gateway, tmp_path)

    preview = service.preview(DAY, [])
    result = service.execute(preview, [])

    assert result.verified, result
    assert sorted(gateway.deleted_ids) == [201, 202]
    assert [entry.remote_id for entry in gateway.get_day(DAY)] == [204]


def test_existing_break_with_other_comment_counts_as_present(tmp_path) -> None:
    gateway = FakeGateway(
        [remote(210, "12:00", "12:30", "Mittag", code="P", project=False)]
    )
    pause = TimeBlock(id="p", date=DAY, start_time="12:00", end_time="12:30", block_type="break")

    preview = make_service(gateway, tmp_path).preview(DAY, [pause])

    assert [action.kind for action in preview.plan.actions] == ["already_present"]
    assert preview.deletes == ()


def test_revision_aware_gateway_enriches_revision_and_normalizes_pause_project() -> None:
    listed = RemoteTimeEntry(
        301, 0, DAY, "12:00", "12:30", project_number="[ohne Auftrag]", cost_type_code="P"
    )
    detail = replace(
        listed,
        revision=9,
        status="STATUS_OFFEN",
        raw={"RevisionCount": 9},
        delete_guards_complete=True,
    )

    class Inner:
        def get_day(self, day):
            return [listed]

        def get_time_entry(self, remote_id):
            return detail

        def get_projects(self, day):
            return ["passthrough"]

    gateway = RevisionAwareGateway(Inner())
    [entry] = gateway.get_day(DAY)

    assert entry.revision == 9
    assert entry.project_number == ""
    assert entry.delete_guards_complete
    assert gateway.get_projects(DAY) == ["passthrough"]
