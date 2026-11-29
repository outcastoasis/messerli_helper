from __future__ import annotations

from dataclasses import replace

import pytest

from app.integrations.messerli_web.errors import (
    AmbiguousWriteError,
    ApiContractError,
    RemoteBusinessError,
)
from app.integrations.messerli_web.models import (
    ConnectionStatus,
    RemoteCostType,
    RemoteDayContext,
    RemoteProject,
    RemoteTimeEntry,
    SetTimeResult,
)
from app.models.time_block import TimeBlock
from app.integrations.messerli_web.mapper import map_time_entry
from app.services.sync_service import SyncService
from app.services.sync_state_service import SyncLink, SyncStateService
from app.services.background_sync_service import (
    BackgroundSyncService,
    BackgroundSyncStateService,
)


class FakeGateway:
    def __init__(self, entries=None, *, ambiguous=False) -> None:
        self.entries = list(entries or [])
        self.ambiguous = ambiguous
        self.posts = []
        self.deleted_ids = []
        self.context_reads = 0
        self.project_reads = 0
        self.cost_type_reads = 0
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
        self.context_reads += 1
        return RemoteDayContext(
            day, tuple(self.projects.values()), tuple(self.cost_types), 2, 2
        )

    def get_projects(self, day):
        return list(self.projects.values())

    def resolve_project(self, day, project_number):
        self.project_reads += 1
        return self.projects[project_number]

    def get_cost_types(self, day, project_recid):
        self.cost_type_reads += 1
        return self.cost_types

    def set_time(self, payload):
        self.posts.append(payload)
        remote_id = payload["Recid"] or (max([item.remote_id for item in self.entries] + [100]) + 1)
        current = next((item for item in self.entries if item.remote_id == remote_id), None)
        revision = (current.revision + 1) if current else 1
        created = RemoteTimeEntry(
            remote_id,
            revision,
            payload["Datum"],
            payload["Von"].replace(".25", ":15").replace(".50", ":30").replace(".75", ":45").replace(".00", ":00"),
            payload["Bis"].replace(".25", ":15").replace(".50", ":30").replace(".75", ":45").replace(".00", ":00"),
            payload["Auftrag_Recid"] or None,
            "12345" if payload["Auftrag_Recid"] else "",
            payload["Kostenart_Key"],
            "30.06" if payload["Kostenart_Key"] == "dynamic-30-06" else "P",
            payload["Bemerkungen"],
            "STATUS_OFFEN",
        )
        self.entries = [item for item in self.entries if item.remote_id != remote_id]
        self.entries.append(created)
        if self.ambiguous:
            self.ambiguous = False
            raise AmbiguousWriteError("lost response")
        return SetTimeResult(remote_id, revision)

    def delete_time(self, remote_id, day):
        self.deleted_ids.append(remote_id)
        self.entries = [
            item
            for item in self.entries
            if not (item.remote_id == remote_id and item.date == day)
        ]


def work_block(comment="Programmierung") -> TimeBlock:
    return TimeBlock(
        id="local-work",
        date="2026-09-07",
        start_time="08:00",
        end_time="09:00",
        project_number="12345",
        cost_type_code="30.06",
        comment=comment,
        remark="Ing. Programmierung",
    )


def remote_work(comment="Programmierung", *, revision=1, locked=False) -> RemoteTimeEntry:
    return RemoteTimeEntry(
        101,
        revision,
        "2026-09-07",
        "08:00",
        "09:00",
        77,
        "12345",
        "dynamic-30-06",
        "30.06",
        comment,
        "STATUS_OFFEN",
        locked,
        delete_guards_complete=True,
    )


def test_background_sync_writes_enabled_day_once_and_resumes_idempotently(tmp_path) -> None:
    gateway = FakeGateway()
    state = BackgroundSyncStateService(tmp_path)
    service = BackgroundSyncService(
        SyncService(gateway, SyncStateService(tmp_path)), state
    )

    first = service.run_day("2026-09-07", [work_block()])
    second = service.run_day("2026-09-07", [work_block()])

    assert first.status == "succeeded"
    assert second.status == "current"
    assert len(gateway.posts) == 1
    saved = state.get("2026-09-07")
    assert saved is not None
    assert saved.status == "current"
    assert saved.pending_local_ids == ()
    assert saved.last_success_at


def test_background_sync_aborts_whole_day_before_write_when_one_block_conflicts(
    tmp_path,
) -> None:
    conflicting = RemoteTimeEntry(
        88,
        1,
        "2026-09-07",
        "09:00",
        "10:00",
        77,
        "12345",
        "dynamic-30-06",
        "30.06",
        "Fremder Eintrag",
        "STATUS_OFFEN",
    )
    clean = work_block()
    blocked = TimeBlock.from_dict(
        {
            **work_block("Konflikt").to_dict(),
            "id": "local-conflict",
            "start_time": "09:00",
            "end_time": "10:00",
        }
    )
    gateway = FakeGateway([conflicting])
    service = BackgroundSyncService(
        SyncService(gateway, SyncStateService(tmp_path)),
        BackgroundSyncStateService(tmp_path),
    )

    result = service.run_day("2026-09-07", [clean, blocked])

    assert result.status == "conflict"
    assert gateway.posts == []


def test_background_state_file_contains_status_but_no_credentials(tmp_path) -> None:
    state = BackgroundSyncStateService(tmp_path)
    state.mark_retry(
        "2026-09-07", {"local-work"}, "Verbindung fehlgeschlagen; später erneut."
    )

    content = (tmp_path / "sync" / "background_status.json").read_text(
        encoding="utf-8"
    )

    assert "local-work" in content
    assert "password" not in content.casefold()
    assert "cookie" not in content.casefold()
    assert state.get("2026-09-07").status == "retry"


def test_existing_lunch_is_skipped_by_cost_type_and_interval(tmp_path) -> None:
    gateway = FakeGateway(
        [RemoteTimeEntry(55, 1, "2026-09-07", "12:00", "13:00", None, "", "any-key", "P", "")]
    )
    block = TimeBlock(
        id="lunch",
        date="2026-09-07",
        start_time="12:00",
        end_time="13:00",
        block_type="break",
        remark="Mittag",
    )
    plan = SyncService(gateway, SyncStateService(tmp_path)).plan("2026-09-07", [block])
    assert plan.actions[0].kind == "already_present"
    assert not plan.writable_actions


def test_standard_remote_lunch_is_found_inside_longer_local_break(tmp_path) -> None:
    gateway = FakeGateway(
        [
            RemoteTimeEntry(
                55,
                1,
                "2026-09-07",
                "12:00",
                "13:00",
                None,
                "",
                "server-pause-key",
                "P",
                "",
            )
        ]
    )
    block = TimeBlock(
        id="long-lunch",
        date="2026-09-07",
        start_time="12:00",
        end_time="13:15",
        block_type="break",
        remark="Mittag",
    )
    plan = SyncService(gateway, SyncStateService(tmp_path)).plan(
        "2026-09-07", [block]
    )
    assert plan.actions[0].kind == "already_present"
    assert plan.actions[0].remote_id == 55
    assert not plan.writable_actions


def test_empty_helper_day_inspection_keeps_all_remote_entries_and_never_writes(
    tmp_path,
) -> None:
    entries = [
        RemoteTimeEntry(
            remote_id=number,
            revision=1,
            date="2026-09-02",
            start_time=f"{7 + number:02d}:00",
            end_time=f"{8 + number:02d}:00",
            cost_type_key=f"key-{number}",
            cost_type_code="P" if number == 5 else "30.03",
        )
        for number in range(1, 8)
    ]
    gateway = FakeGateway(entries)
    inspection = SyncService(gateway, SyncStateService(tmp_path)).inspect(
        "2026-09-02", []
    )
    assert len(inspection.remote_entries) == 7
    assert inspection.sync_plan.actions == ()
    assert gateway.posts == []


def test_one_inspection_caches_same_project_and_cost_type_context(tmp_path) -> None:
    gateway = FakeGateway()
    service = SyncService(gateway, SyncStateService(tmp_path))
    first = work_block()
    second = replace(
        work_block("Meeting"), id="local-two", start_time="09:00", end_time="10:00"
    )
    service.inspect("2026-09-07", [first, second])
    assert gateway.context_reads == 1
    assert gateway.project_reads == 0
    assert gateway.cost_type_reads == 1


def test_exact_foreign_entry_is_skipped_without_taking_ownership(tmp_path) -> None:
    state = SyncStateService(tmp_path)
    plan = SyncService(FakeGateway([remote_work()]), state).plan("2026-09-07", [work_block()])
    assert plan.actions[0].kind == "already_present"
    assert state.load_links() == {}


def test_short_local_project_uses_resolved_full_number_for_existing_entry(
    tmp_path,
) -> None:
    gateway = FakeGateway(
        [
            RemoteTimeEntry(
                101,
                1,
                "2026-09-07",
                "08:00",
                "09:00",
                None,
                "26380.001",
                "dynamic-30-06",
                "30.06",
                "Programmierung",
                "STATUS_OFFEN",
            )
        ]
    )
    gateway.projects = {
        "26380": RemoteProject(380001, "26380.001", "Testprojekt")
    }
    block = replace(work_block(), project_number="26380")

    plan = SyncService(gateway, SyncStateService(tmp_path)).plan(
        "2026-09-07", [block]
    )

    assert plan.actions[0].kind == "already_present"
    assert plan.actions[0].desired.project_number == "26380.001"


def test_overlap_and_locked_entries_are_visible_conflicts(tmp_path) -> None:
    overlapping = replace(remote_work(locked=True), start_time="08:30", end_time="09:30")
    plan = SyncService(FakeGateway([overlapping]), SyncStateService(tmp_path)).plan(
        "2026-09-07", [work_block()]
    )
    assert plan.actions[0].kind == "protected"


def test_create_is_verified_linked_and_second_plan_is_idempotent(tmp_path) -> None:
    gateway = FakeGateway()
    state = SyncStateService(tmp_path)
    service = SyncService(gateway, state)
    block = work_block()
    plan = service.plan("2026-09-07", [block])
    assert plan.actions[0].kind == "create"

    result = service.execute(
        plan, confirmed_plan_id=plan.plan_id, approved_local_ids={block.id}
    )

    assert result.items[0].success
    assert len(gateway.posts) == 1
    assert state.load_links()[block.id].remote_id == result.items[0].remote_id
    second = service.plan("2026-09-07", [block])
    assert second.actions[0].kind == "already_present"
    assert not second.writable_actions


def test_changed_remote_revision_blocks_update(tmp_path) -> None:
    gateway = FakeGateway([remote_work(revision=2, comment="Extern geändert")])
    state = SyncStateService(tmp_path)
    state.save_links(
        {
            "local-work": SyncLink(
                101, 1, "2026-09-07", "old-local", "old-remote"
            )
        }
    )
    plan = SyncService(gateway, state).plan("2026-09-07", [work_block("Lokal geändert")])
    assert plan.actions[0].kind == "conflict"


def test_ambiguous_post_is_recovered_by_rereading_day(tmp_path) -> None:
    gateway = FakeGateway(ambiguous=True)
    service = SyncService(gateway, SyncStateService(tmp_path))
    block = work_block()
    plan = service.plan("2026-09-07", [block])
    result = service.execute(
        plan, confirmed_plan_id=plan.plan_id, approved_local_ids={block.id}
    )
    assert result.items[0].success
    assert "erneutes Lesen" in result.items[0].message
    assert len(gateway.posts) == 1


def test_unavailable_cost_type_is_a_conflict(tmp_path) -> None:
    gateway = FakeGateway()
    gateway.cost_types = [
        RemoteCostType("dynamic-30-06", "30.06", "30.06 : RTS", is_available=False)
    ]
    plan = SyncService(gateway, SyncStateService(tmp_path)).plan(
        "2026-09-07", [work_block()]
    )
    assert plan.actions[0].kind == "conflict"


def test_local_only_change_plans_revision_checked_update(tmp_path) -> None:
    gateway = FakeGateway()
    state = SyncStateService(tmp_path)
    service = SyncService(gateway, state)
    original = work_block()
    create_plan = service.plan("2026-09-07", [original])
    service.execute(
        create_plan,
        confirmed_plan_id=create_plan.plan_id,
        approved_local_ids={original.id},
    )

    changed = work_block("Neue lokale Bemerkung")
    update_plan = service.plan("2026-09-07", [changed])
    assert update_plan.actions[0].kind == "update"
    assert update_plan.actions[0].remote_revision == 1
    result = service.execute(
        update_plan,
        confirmed_plan_id=update_plan.plan_id,
        approved_local_ids={changed.id},
    )
    assert result.items[0].success
    assert gateway.posts[-1]["RevisionCount"] == 1
    assert gateway.posts[-1]["ZeitpunkteingabeFormat"] == 2
    assert gateway.posts[-1]["ZeitdauereingabeFormat"] == 2
    assert service.plan("2026-09-07", [changed]).actions[0].kind == "already_present"


def test_repeated_planning_is_deterministic(tmp_path) -> None:
    service = SyncService(FakeGateway(), SyncStateService(tmp_path))
    block = work_block()
    first = service.plan("2026-09-07", [block])
    second = service.plan("2026-09-07", [block])
    assert first == second


def test_missing_server_time_format_blocks_all_writes(tmp_path) -> None:
    gateway = FakeGateway()
    gateway.get_day_context = lambda day: RemoteDayContext(
        day, tuple(gateway.projects.values()), tuple(gateway.cost_types), 2, None
    )
    service = SyncService(gateway, SyncStateService(tmp_path))
    plan = service.plan("2026-09-07", [work_block()])
    assert not plan.write_contract_complete
    with pytest.raises(RuntimeError, match="Übertragung bleibt gesperrt"):
        service.execute(
            plan,
            confirmed_plan_id=plan.plan_id,
            approved_local_ids={"local-work"},
        )
    assert gateway.posts == []


def test_removed_owned_entry_is_only_a_delete_proposal(tmp_path) -> None:
    gateway = FakeGateway()
    state = SyncStateService(tmp_path)
    service = SyncService(gateway, state)
    block = work_block()
    plan = service.plan("2026-09-07", [block])
    service.execute(plan, confirmed_plan_id=plan.plan_id, approved_local_ids={block.id})
    deletion_plan = service.plan("2026-09-07", [])
    assert deletion_plan.actions[0].kind == "delete_proposal"
    assert not deletion_plan.writable_actions


def test_delete_selected_deletes_only_explicit_preview_recids(tmp_path) -> None:
    first = remote_work()
    second = replace(
        remote_work("Meeting"),
        remote_id=102,
        start_time="09:00",
        end_time="10:00",
    )
    gateway = FakeGateway([first, second])
    state = SyncStateService(tmp_path)
    state.set_link(
        "local-work",
        SyncLink(101, 1, "2026-09-07", "LOCAL", "REMOTE"),
    )
    result = SyncService(gateway, state).delete_selected(
        "2026-09-07", (first, second), {first.remote_id}
    )

    assert gateway.deleted_ids == [101]
    assert [item.remote_id for item in gateway.entries] == [102]
    assert len(result.items) == 1
    assert result.items[0].success
    assert state.load_links() == {}


def test_delete_selected_rejects_protected_unknown_and_changed_entries(
    tmp_path,
) -> None:
    preview = remote_work()
    protected = replace(
        remote_work(), remote_id=102, start_time="09:00", end_time="10:00", locked=True
    )
    gateway = FakeGateway([replace(preview, revision=2), protected])
    result = SyncService(gateway, SyncStateService(tmp_path)).delete_selected(
        "2026-09-07", (preview, protected), {101, 102, 999}
    )

    assert gateway.deleted_ids == []
    assert {item.remote_id for item in result.items} == {101, 102, 999}
    assert all(not item.success for item in result.items)


def test_ambiguous_delete_is_not_retried_and_is_confirmed_by_day_read(
    tmp_path,
) -> None:
    class AmbiguousDeleteGateway(FakeGateway):
        def delete_time(self, remote_id, day):
            super().delete_time(remote_id, day)
            raise AmbiguousWriteError("Antwort verloren")

    preview = remote_work()
    gateway = AmbiguousDeleteGateway([preview])
    result = SyncService(gateway, SyncStateService(tmp_path)).delete_selected(
        "2026-09-07", (preview,), {preview.remote_id}
    )

    assert gateway.deleted_ids == [101]
    assert result.items[0].success
    assert "unklarer Antwort" in result.items[0].message


def test_delete_selected_never_deletes_without_explicit_selection(tmp_path) -> None:
    preview = remote_work()
    gateway = FakeGateway([preview])

    result = SyncService(gateway, SyncStateService(tmp_path)).delete_selected(
        "2026-09-07", (preview,), set()
    )

    assert gateway.deleted_ids == []
    assert result.items == ()


def test_delete_selected_reports_serial_partial_results(tmp_path) -> None:
    class PartialDeleteGateway(FakeGateway):
        def delete_time(self, remote_id, day):
            if remote_id == 102:
                self.deleted_ids.append(remote_id)
                raise RemoteBusinessError("Löschen abgelehnt")
            super().delete_time(remote_id, day)

    first = remote_work()
    second = replace(
        remote_work("Meeting"),
        remote_id=102,
        start_time="09:00",
        end_time="10:00",
    )
    gateway = PartialDeleteGateway([first, second])

    result = SyncService(gateway, SyncStateService(tmp_path)).delete_selected(
        "2026-09-07", (first, second), {101, 102}
    )

    assert gateway.deleted_ids == [101, 102]
    assert [item.success for item in result.items] == [True, False]
    assert [item.remote_id for item in gateway.entries] == [102]


def test_all_rts_codes_are_resolved_from_server_keys(tmp_path) -> None:
    gateway = FakeGateway()
    gateway.cost_types = [
        RemoteCostType(f"server-key-{number}", f"30.{number:02d}", f"30.{number:02d} : RTS")
        for number in range(1, 14)
    ]
    blocks = []
    for number in range(1, 14):
        start_minutes = 6 * 60 + (number - 1) * 15
        end_minutes = start_minutes + 15
        blocks.append(
            TimeBlock(
                id=f"local-{number}",
                date="2026-09-07",
                start_time=f"{start_minutes // 60:02d}:{start_minutes % 60:02d}",
                end_time=f"{end_minutes // 60:02d}:{end_minutes % 60:02d}",
                project_number="12345",
                cost_type_code=f"30.{number:02d}",
                comment="Test",
                remark="Admin",
            )
        )
    plan = SyncService(gateway, SyncStateService(tmp_path)).plan(
        "2026-09-07", blocks
    )
    assert all(action.kind == "create" for action in plan.actions)
    assert {action.desired.cost_type_key for action in plan.actions} == {
        f"server-key-{number}" for number in range(1, 14)
    }


@pytest.mark.parametrize("field", ["RevisionCount", "Status", "Gesperrt", "ReadOnlyMessage"])
@pytest.mark.parametrize("bad_value", ["missing", None, "invalid"])
def test_delete_missing_or_invalid_guards_never_writes(tmp_path, field, bad_value):
    payload = {
        "Recid": 101, "Datum": "2026-09-07", "Von": "08.00", "Bis": "09.00",
        "RevisionCount": 1, "Status": "offen", "Gesperrt": False, "ReadOnlyMessage": "",
    }
    if bad_value == "missing":
        del payload[field]
    else:
        payload[field] = 123 if field in {"Status", "ReadOnlyMessage"} and bad_value == "invalid" else bad_value
    incomplete = map_time_entry(payload)
    assert not incomplete.delete_guards_complete
    gateway = FakeGateway([incomplete])
    result = SyncService(gateway, SyncStateService(tmp_path)).delete_selected(
        incomplete.date, (incomplete,), {101}
    )
    assert gateway.deleted_ids == []
    assert not result.items[0].success
    assert "Schutzfelder" in result.items[0].message


def test_delete_fresh_detail_must_still_have_complete_guards(tmp_path):
    preview = remote_work()
    gateway = FakeGateway([replace(preview, delete_guards_complete=False)])
    result = SyncService(gateway, SyncStateService(tmp_path)).delete_selected(
        preview.date, (preview,), {101}
    )
    assert not result.items[0].success
    assert gateway.deleted_ids == []


def test_delete_explicit_zero_revision_and_false_lock_are_valid(tmp_path):
    entry = map_time_entry({
        "Recid": 101, "Datum": "2026-09-07", "Von": "08.00", "Bis": "09.00",
        "RevisionCount": 0, "ZerfStatus": "offen", "IsBookingLocked": "false",
        "ReadOnlyMessage": "",
    })
    assert entry.delete_guards_complete
    gateway = FakeGateway([entry])
    result = SyncService(gateway, SyncStateService(tmp_path)).delete_selected(
        entry.date, (entry,), {101}
    )
    assert result.items[0].success
    assert gateway.deleted_ids == [101]


@pytest.mark.parametrize("update", [False, True])
@pytest.mark.parametrize("protection", [{}, {"locked": True}, {"read_only_message": "gesperrt"}])
def test_execute_rechecks_new_overlaps_before_each_post(tmp_path, update, protection):
    gateway = FakeGateway()
    service = SyncService(gateway, SyncStateService(tmp_path))
    block = work_block()
    if update:
        initial = service.plan(block.date, [block])
        service.execute(initial, confirmed_plan_id=initial.plan_id, approved_local_ids={block.id})
        block = replace(block, comment="Lokal geändert")
    plan = service.plan(block.date, [block])
    gateway.posts.clear()
    gateway.entries.append(replace(
        remote_work(), remote_id=999, start_time="08:30", end_time="09:30", **protection
    ))
    result = service.execute(plan, confirmed_plan_id=plan.plan_id, approved_local_ids={block.id})
    assert gateway.posts == []
    assert not result.items[0].success
    assert "Überschneidung" in result.items[0].message


@pytest.mark.parametrize("error_type", [ApiContractError, RemoteBusinessError, AmbiguousWriteError])
@pytest.mark.parametrize("accepted", [False, True])
def test_execute_rereads_all_uncertain_write_errors(tmp_path, error_type, accepted):
    class UncertainGateway(FakeGateway):
        def __init__(self):
            super().__init__()
            self.events = []

        def get_day(self, day):
            self.events.append("read")
            return super().get_day(day)

        def set_time(self, payload):
            self.events.append("write")
            if accepted:
                super().set_time(payload)
            raise error_type("Unklare Antwort")

    gateway = UncertainGateway()
    service = SyncService(gateway, SyncStateService(tmp_path))
    first = work_block()
    second = replace(first, id="second", start_time="10:00", end_time="11:00")
    blocks = [first] if accepted else [first, second]
    plan = service.plan(first.date, blocks)
    gateway.events.clear()
    result = service.execute(plan, confirmed_plan_id=plan.plan_id, approved_local_ids={b.id for b in blocks})
    assert gateway.events == ["read", "write", "read"]
    assert result.items[0].success is accepted
    if not accepted:
        assert len(result.items) == 2
        assert "Nicht ausgeführt" in result.items[1].message


def test_execute_stops_if_uncertain_write_cannot_be_reread(tmp_path):
    class UnreadableGateway(FakeGateway):
        def set_time(self, payload):
            super().set_time(payload)
            raise ApiContractError("Ungültiges JSON")

        def get_day(self, day):
            if self.posts:
                raise RemoteBusinessError("Tagesabruf fehlgeschlagen")
            return super().get_day(day)

    gateway = UnreadableGateway()
    service = SyncService(gateway, SyncStateService(tmp_path))
    first = work_block()
    second = replace(first, id="second", start_time="10:00", end_time="11:00")
    plan = service.plan(first.date, [first, second])
    result = service.execute(plan, confirmed_plan_id=plan.plan_id, approved_local_ids={first.id, second.id})
    assert len(gateway.posts) == 1
    assert [item.success for item in result.items] == [False, False]
    assert "Nicht ausgeführt" in result.items[1].message


@pytest.mark.parametrize("change", ["removed", "modified", "added"])
def test_delete_detects_collateral_changes_and_stops(tmp_path, change):
    class CollateralGateway(FakeGateway):
        def delete_time(self, remote_id, day):
            super().delete_time(remote_id, day)
            if change == "removed":
                self.entries = [entry for entry in self.entries if entry.remote_id != 102]
            elif change == "modified":
                self.entries = [replace(entry, comment="Extern geändert") if entry.remote_id == 102 else entry for entry in self.entries]
            else:
                self.entries.append(replace(remote_work(), remote_id=104))

    entries = (remote_work(), replace(remote_work(), remote_id=102), replace(remote_work(), remote_id=103))
    gateway = CollateralGateway(entries)
    result = SyncService(gateway, SyncStateService(tmp_path)).delete_selected(
        entries[0].date, entries, {101, 103}
    )
    assert gateway.deleted_ids == [101]
    assert [item.success for item in result.items] == [False, False]
    assert "Unerwartete Änderung" in result.items[0].message
    assert "Nicht ausgeführt" in result.items[1].message


def test_delete_stops_when_post_read_fails(tmp_path):
    class UnreadableGateway(FakeGateway):
        def get_day(self, day):
            if self.deleted_ids:
                raise RemoteBusinessError("Tagesabruf fehlgeschlagen")
            return super().get_day(day)

    entries = (remote_work(), replace(remote_work(), remote_id=102))
    gateway = UnreadableGateway(entries)
    result = SyncService(gateway, SyncStateService(tmp_path)).delete_selected(
        entries[0].date, entries, {101, 102}
    )
    assert gateway.deleted_ids == [101]
    assert [item.success for item in result.items] == [False, False]
    assert "Nicht ausgeführt" in result.items[1].message


def test_delete_duplicate_preview_ids_are_rejected_before_any_attempt(tmp_path):
    class UnchangedGateway(FakeGateway):
        def delete_time(self, remote_id, day):
            self.deleted_ids.append(remote_id)

    first = remote_work()
    gateway = UnchangedGateway([first])
    result = SyncService(gateway, SyncStateService(tmp_path)).delete_selected(
        first.date, (first, first), {101}
    )
    assert gateway.deleted_ids == []
    assert len(result.items) == 1
    assert not result.items[0].success
    assert "Doppelte Recids" in result.items[0].message


@pytest.mark.parametrize("failure", ["read", "mismatch"])
def test_execute_stops_after_unverified_success_response(tmp_path, failure):
    class UnverifiedGateway(FakeGateway):
        def get_time_entry(self, remote_id):
            if failure == "read":
                raise RemoteBusinessError("Detailabruf fehlgeschlagen")
            return replace(super().get_time_entry(remote_id), comment="Abweichender Inhalt")

    gateway = UnverifiedGateway()
    service = SyncService(gateway, SyncStateService(tmp_path))
    first = work_block()
    second = replace(first, id="second", start_time="10:00", end_time="11:00")
    plan = service.plan(first.date, [first, second])
    result = service.execute(plan, confirmed_plan_id=plan.plan_id, approved_local_ids={first.id, second.id})
    assert len(gateway.posts) == 1
    assert [item.success for item in result.items] == [False, False]
    assert "Nicht ausgeführt" in result.items[1].message


def test_delete_honors_new_day_list_protection_even_if_details_still_open(tmp_path):
    preview = remote_work()
    gateway = FakeGateway([replace(preview, locked=True)])
    gateway.get_time_entry = lambda remote_id: preview
    result = SyncService(gateway, SyncStateService(tmp_path)).delete_selected(
        preview.date, (preview,), {101}
    )
    assert gateway.deleted_ids == []
    assert not result.items[0].success
