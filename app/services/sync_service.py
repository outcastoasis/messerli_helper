from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict
from typing import Any

from app.constants import BLOCK_TYPE_BREAK
from app.integrations.messerli_web.errors import (
    AmbiguousWriteError,
    CostTypeResolutionError,
    MesserliWebError,
    ProjectResolutionError,
)
from app.integrations.messerli_web.mapper import (
    normalize_cost_type_code,
    normalize_project_number,
)
from app.integrations.messerli_web.models import (
    RemoteCostType,
    RemoteDayContext,
    RemoteProject,
    RemoteTimeEntry,
)
from app.integrations.time_tracking_gateway import TimeTrackingGateway
from app.models.sync import (
    DayInspectionResult,
    DeleteItemResult,
    DeleteRunResult,
    DesiredTimeEntry,
    SyncAction,
    SyncItemResult,
    SyncPlan,
    SyncRunResult,
)
from app.models.time_block import TimeBlock
from app.services.sync_state_service import SyncLink, SyncStateService
from app.utils.time_utils import format_messerli_time

logger = logging.getLogger(__name__)


def _normalize_text(value: str) -> str:
    return " ".join(value.split()).casefold()


def _canonical_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest().upper()


def desired_payload_hash(desired: DesiredTimeEntry) -> str:
    return _canonical_hash(
        {
            "date": desired.date,
            "start_time": desired.start_time,
            "end_time": desired.end_time,
            "project_recid": desired.project_recid,
            "project_number": desired.project_number.strip(),
            "cost_type_key": desired.cost_type_key,
            "cost_type_code": desired.cost_type_code,
            "comment": _normalize_text(desired.comment),
        }
    )


def remote_payload_hash(remote: RemoteTimeEntry) -> str:
    return _canonical_hash(
        {
            "date": remote.date,
            "start_time": remote.start_time,
            "end_time": remote.end_time,
            "project_recid": remote.project_recid,
            "project_number": remote.project_number.strip(),
            "cost_type_key": remote.cost_type_key,
            "cost_type_code": remote.cost_type_code,
            "comment": _normalize_text(remote.comment),
        }
    )


class SyncService:
    """Deterministic read/plan/write orchestration with duplicate protection."""

    OPEN_STATUSES = {"", "STATUS_OFFEN", "OFFEN", "OPEN"}

    def __init__(
        self, gateway: TimeTrackingGateway, state_service: SyncStateService
    ) -> None:
        self.gateway = gateway
        self.state_service = state_service

    def plan(self, day: str, blocks: list[TimeBlock]) -> SyncPlan:
        return self.inspect(day, blocks).sync_plan

    def inspect(self, day: str, blocks: list[TimeBlock]) -> DayInspectionResult:
        remote_entries = sorted(
            self.gateway.get_day(day),
            key=lambda item: (item.start_time, item.end_time, item.remote_id),
        )
        day_context = self.gateway.get_day_context(day)
        plan = self._build_plan(day, blocks, remote_entries, day_context)
        return DayInspectionResult(
            date=day,
            remote_entries=tuple(remote_entries),
            day_context=day_context,
            sync_plan=plan,
        )

    def _build_plan(
        self,
        day: str,
        blocks: list[TimeBlock],
        remote_entries: list[RemoteTimeEntry],
        day_context: RemoteDayContext,
    ) -> SyncPlan:
        links = self.state_service.load_links()
        actions: list[SyncAction] = []
        available_cost_types: dict[str, RemoteCostType] = {
            item.key: item
            for item in day_context.cost_types
            if item.is_available
        }
        project_cache: dict[str, RemoteProject | None] = {}
        for project in day_context.projects:
            number = normalize_project_number(project.number).casefold()
            if not number:
                continue
            if number in project_cache:
                project_cache[number] = None
            else:
                project_cache[number] = project
        cost_type_cache: dict[int | None, list[RemoteCostType]] = {}
        if day_context.cost_types:
            cost_type_cache[None] = list(day_context.cost_types)

        for block in sorted(blocks, key=lambda item: item.sort_key()):
            unresolved = self._unresolved_desired(block)
            if block.date != day:
                actions.append(
                    SyncAction(
                        "error",
                        block.id,
                        "Lokaler Block gehört zu einem anderen Tag.",
                        desired=unresolved,
                    )
                )
                continue

            lunch = self._matching_lunch(block, remote_entries)
            if lunch is not None:
                actions.append(
                    SyncAction(
                        "already_present",
                        block.id,
                        "Mittagspause ist in ZERF bereits vorhanden.",
                        lunch.remote_id,
                        lunch.revision,
                        DesiredTimeEntry(
                            local_block_id=block.id,
                            date=block.date,
                            start_time=block.start_time,
                            end_time=block.end_time,
                            project_recid=None,
                            project_number="",
                            cost_type_key=lunch.cost_type_key,
                            cost_type_code="P",
                            comment=block.effective_comment,
                        ),
                    )
                )
                continue

            try:
                desired, resolved_cost_types = self._resolve_desired(
                    block, project_cache, cost_type_cache
                )
                available_cost_types.update(
                    {item.key: item for item in resolved_cost_types if item.is_available}
                )
            except (ProjectResolutionError, CostTypeResolutionError, ValueError) as exc:
                actions.append(
                    SyncAction("conflict", block.id, str(exc), desired=unresolved)
                )
                continue
            except MesserliWebError as exc:
                actions.append(
                    SyncAction("error", block.id, str(exc), desired=unresolved)
                )
                continue

            link = links.get(block.id)
            linked_remote = (
                next(
                    (item for item in remote_entries if item.remote_id == link.remote_id),
                    None,
                )
                if link
                else None
            )
            if link and linked_remote is not None:
                actions.append(self._plan_linked(desired, linked_remote, link))
                continue

            exact = next(
                (item for item in remote_entries if self._entries_equal(desired, item)),
                None,
            )
            if exact is not None:
                if self._is_protected(exact):
                    actions.append(
                        SyncAction(
                            "protected",
                            block.id,
                            "Fachlich identischer ZERF-Eintrag ist bereits vorhanden und geschützt.",
                            exact.remote_id,
                            exact.revision,
                            desired,
                        )
                    )
                    continue
                actions.append(
                    SyncAction(
                        "already_present",
                        block.id,
                        "Fachlich identischer ZERF-Eintrag ist bereits vorhanden (fremdverwaltet).",
                        exact.remote_id,
                        exact.revision,
                        desired,
                    )
                )
                continue

            overlaps = [
                item for item in remote_entries if self._overlaps(desired, item)
            ]
            if overlaps:
                protected = next((item for item in overlaps if self._is_protected(item)), None)
                item = protected or overlaps[0]
                kind = "protected" if protected else "conflict"
                reason = (
                    "Überschneidender ZERF-Eintrag ist gesperrt oder schreibgeschützt."
                    if protected
                    else "Lokaler Block überschneidet einen vorhandenen ZERF-Eintrag."
                )
                actions.append(
                    SyncAction(
                        kind,
                        block.id,
                        reason,
                        item.remote_id,
                        item.revision,
                        desired,
                    )
                )
                continue

            actions.append(
                SyncAction(
                    "create", block.id, "Kein entsprechender ZERF-Eintrag vorhanden.", desired=desired
                )
            )

        local_ids = {block.id for block in blocks}
        for local_id, link in sorted(links.items()):
            if link.date != day or local_id in local_ids:
                continue
            remote = next(
                (item for item in remote_entries if item.remote_id == link.remote_id), None
            )
            if remote is None:
                continue
            if self._is_protected(remote):
                actions.append(
                    SyncAction(
                        "protected", local_id, "Verknüpfter entfernter Block ist geschützt.", remote.remote_id, remote.revision
                    )
                )
            elif (
                remote.revision == link.remote_revision
                and remote_payload_hash(remote)
                == (link.last_remote_payload_hash or link.last_payload_hash)
            ):
                actions.append(
                    SyncAction(
                        "delete_proposal",
                        local_id,
                        "Helper-eigener, unveränderter Eintrag wurde lokal entfernt; keine automatische Löschung.",
                        remote.remote_id,
                        remote.revision,
                    )
                )
            else:
                actions.append(
                    SyncAction(
                        "conflict", local_id, "Entfernter lokaler Block wurde in ZERF verändert.", remote.remote_id, remote.revision
                    )
                )

        actions.sort(
            key=lambda item: (
                item.desired.start_time if item.desired else "99:99",
                item.local_block_id,
                item.kind,
                item.remote_id or 0,
            )
        )
        plan_id = _canonical_hash(
            {
                "date": day,
                "actions": [
                    {
                        "kind": item.kind,
                        "local": item.local_block_id,
                        "remote": item.remote_id,
                        "revision": item.remote_revision,
                        "desired": asdict(item.desired) if item.desired else None,
                    }
                    for item in actions
                ],
            }
        )
        return SyncPlan(
            day,
            tuple(actions),
            plan_id,
            tuple(
                sorted(
                    available_cost_types.values(),
                    key=lambda item: (item.code, item.name, item.key),
                )
            ),
            day_context.time_input_format,
            day_context.duration_input_format,
        )

    def _resolve_desired(
        self,
        block: TimeBlock,
        project_cache: dict[str, RemoteProject | None],
        cost_type_cache: dict[int | None, list[RemoteCostType]],
    ) -> tuple[DesiredTimeEntry, list[RemoteCostType]]:
        project_recid: int | None = None
        if block.project_number.strip():
            normalized_project = normalize_project_number(
                block.project_number
            ).casefold()
            if normalized_project in project_cache:
                project = project_cache[normalized_project]
                if project is None:
                    raise ProjectResolutionError(
                        f"Auftrag {block.project_number!r} ist in ZERF mehrdeutig."
                    )
            else:
                project = self.gateway.resolve_project(
                    block.date, block.project_number
                )
                project_cache[normalized_project] = project
            project_recid = project.recid
        cost_types = cost_type_cache.get(project_recid)
        if cost_types is None:
            cost_types = self.gateway.get_cost_types(block.date, project_recid)
            cost_type_cache[project_recid] = cost_types
        normalized_cost_type = normalize_cost_type_code(
            block.cost_type_code
        ).casefold()
        matches = [
            item
            for item in cost_types
            if normalize_cost_type_code(item.code).casefold() == normalized_cost_type
        ]
        if len(matches) != 1:
            qualifier = "nicht verfügbar" if not matches else "mehrdeutig"
            raise CostTypeResolutionError(
                f"Kostenart {block.cost_type_code!r} ist für diesen Auftrag {qualifier}."
            )
        cost_type = matches[0]
        if not cost_type.is_available:
            raise CostTypeResolutionError(
                f"Kostenart {block.cost_type_code!r} ist in ZERF deaktiviert."
            )
        return DesiredTimeEntry(
            local_block_id=block.id,
            date=block.date,
            start_time=block.start_time,
            end_time=block.end_time,
            project_recid=project_recid,
            project_number=project.number if project_recid is not None else "",
            cost_type_key=cost_type.key,
            cost_type_code=cost_type.code,
            comment=block.effective_comment,
        ), cost_types

    @staticmethod
    def _unresolved_desired(block: TimeBlock) -> DesiredTimeEntry:
        return DesiredTimeEntry(
            local_block_id=block.id,
            date=block.date,
            start_time=block.start_time,
            end_time=block.end_time,
            project_recid=None,
            project_number=block.project_number.strip(),
            cost_type_key="",
            cost_type_code=block.cost_type_code,
            comment=block.effective_comment,
        )

    def _plan_linked(
        self, desired: DesiredTimeEntry, remote: RemoteTimeEntry, link: SyncLink
    ) -> SyncAction:
        if self._is_protected(remote):
            return SyncAction(
                "protected", desired.local_block_id, "Verknüpfter Eintrag ist gesperrt oder schreibgeschützt.", remote.remote_id, remote.revision, desired
            )
        local_changed = desired_payload_hash(desired) != link.last_payload_hash
        remote_changed = remote.revision != link.remote_revision
        if link.last_remote_payload_hash:
            remote_changed = remote_changed or remote_payload_hash(remote) != link.last_remote_payload_hash
        if self._entries_equal(desired, remote):
            return SyncAction(
                "already_present", desired.local_block_id, "Verknüpfter Eintrag ist unverändert vorhanden.", remote.remote_id, remote.revision, desired
            )
        if remote_changed:
            return SyncAction(
                "conflict", desired.local_block_id, "Verknüpfter ZERF-Eintrag wurde zwischenzeitlich geändert.", remote.remote_id, remote.revision, desired
            )
        if local_changed:
            return SyncAction(
                "update", desired.local_block_id, "Nur der lokale Helper-Block wurde geändert.", remote.remote_id, remote.revision, desired
            )
        return SyncAction(
            "conflict", desired.local_block_id, "Verknüpfter Eintrag weicht unerwartet vom letzten Stand ab.", remote.remote_id, remote.revision, desired
        )

    @staticmethod
    def _matching_lunch(
        block: TimeBlock, remote_entries: list[RemoteTimeEntry]
    ) -> RemoteTimeEntry | None:
        if block.block_type != BLOCK_TYPE_BREAK:
            return None
        for remote in remote_entries:
            same_interval = (
                remote.start_time == block.start_time and remote.end_time == block.end_time
            )
            standard_lunch = (
                remote.start_time == "12:00"
                and remote.end_time == "13:00"
                and block.start_minutes <= 12 * 60
                and block.end_minutes >= 13 * 60
            )
            if (
                remote.date == block.date
                and normalize_cost_type_code(remote.cost_type_code).casefold() == "p"
                and (
                same_interval or standard_lunch
                )
            ):
                return remote
        return None

    @classmethod
    def _is_protected(cls, remote: RemoteTimeEntry) -> bool:
        return (
            remote.locked
            or bool(remote.read_only_message.strip())
            or remote.status.strip().upper() not in cls.OPEN_STATUSES
        )

    @staticmethod
    def _entries_equal(desired: DesiredTimeEntry, remote: RemoteTimeEntry) -> bool:
        project_equal = (
            desired.project_recid == remote.project_recid
            if desired.project_recid is not None and remote.project_recid is not None
            else _normalize_text(desired.project_number)
            == _normalize_text(remote.project_number)
        )
        return (
            desired.date == remote.date
            and desired.start_time == remote.start_time
            and desired.end_time == remote.end_time
            and project_equal
            and normalize_cost_type_code(desired.cost_type_code).casefold()
            == normalize_cost_type_code(remote.cost_type_code).casefold()
            and _normalize_text(desired.comment) == _normalize_text(remote.comment)
        )

    @staticmethod
    def _overlaps(desired: DesiredTimeEntry, remote: RemoteTimeEntry) -> bool:
        def minutes(value: str) -> int:
            hour, minute = value.split(":")
            return int(hour) * 60 + int(minute)

        return (
            desired.date == remote.date
            and minutes(desired.start_time) < minutes(remote.end_time)
            and minutes(remote.start_time) < minutes(desired.end_time)
        )

    @staticmethod
    def _set_time_payload(action: SyncAction, plan: SyncPlan) -> dict[str, Any]:
        desired = action.desired
        if desired is None:
            raise ValueError("Schreibaktion enthält keine Zieldaten.")
        start_hour, start_minute = map(int, desired.start_time.split(":"))
        end_hour, end_minute = map(int, desired.end_time.split(":"))
        duration_minutes = (end_hour * 60 + end_minute) - (
            start_hour * 60 + start_minute
        )
        return {
            "Recid": action.remote_id or 0,
            "RevisionCount": action.remote_revision or 0,
            "Datum": desired.date,
            "Auftrag_Recid": desired.project_recid or 0,
            "Kostenart_Key": desired.cost_type_key,
            "Von": format_messerli_time(desired.start_time),
            "Bis": format_messerli_time(desired.end_time),
            "Stunden": f"{duration_minutes / 60:.2f}",
            "Bemerkungen": desired.comment,
            "ZeitpunkteingabeFormat": plan.time_input_format,
            "ZeitdauereingabeFormat": plan.duration_input_format,
        }

    @classmethod
    def _delete_precondition_changed(
        cls, preview: RemoteTimeEntry, current: RemoteTimeEntry
    ) -> bool:
        return any(
            (
                preview.remote_id != current.remote_id,
                preview.revision != current.revision,
                preview.date != current.date,
                preview.status.strip().casefold()
                != current.status.strip().casefold(),
                preview.locked != current.locked,
                _normalize_text(preview.read_only_message)
                != _normalize_text(current.read_only_message),
            )
        )

    def delete_selected(
        self,
        day: str,
        preview_entries: tuple[RemoteTimeEntry, ...],
        selected_remote_ids: set[int],
    ) -> DeleteRunResult:
        """Delete only explicit IDs, with a fresh precheck and post-read per ID."""
        preview_by_id = {entry.remote_id: entry for entry in preview_entries}
        if len(preview_by_id) != len(preview_entries):
            return DeleteRunResult(day, tuple(
                DeleteItemResult(remote_id, False, "Doppelte Recids in der Vorschau; keine Löschung ausgeführt.")
                for remote_id in sorted(selected_remote_ids)
            ))
        ordered_ids = [
            entry.remote_id
            for entry in preview_entries
            if entry.remote_id in selected_remote_ids
        ]
        unknown_ids = sorted(selected_remote_ids - preview_by_id.keys())
        results: list[DeleteItemResult] = [
            DeleteItemResult(
                remote_id,
                False,
                "Die ausgewählte Recid war nicht Bestandteil der bestätigten Vorschau.",
            )
            for remote_id in unknown_ids
        ]

        halted = False
        for remote_id in ordered_ids:
            if halted:
                results.append(DeleteItemResult(
                    remote_id, False,
                    "Nicht ausgeführt: Der vorherige Löschversuch konnte nicht sicher bestätigt werden.",
                ))
                continue
            preview = preview_by_id[remote_id]
            if preview.date != day:
                results.append(
                    DeleteItemResult(
                        remote_id,
                        False,
                        "Der Eintrag gehört nicht zum bestätigten Tag.",
                    )
                )
                continue
            if not preview.delete_guards_complete or self._is_protected(preview):
                results.append(
                    DeleteItemResult(
                        remote_id,
                        False,
                        "Der Eintrag war bereits in der Vorschau geschützt oder seine Schutzfelder waren unvollständig.",
                    )
                )
                continue
            try:
                day_before = self.gateway.get_day(day)
                before_by_id = {entry.remote_id: entry for entry in day_before}
                if (
                    len(before_by_id) != len(day_before)
                    or remote_id not in before_by_id
                    or any(entry.date != day for entry in day_before)
                ):
                    results.append(DeleteItemResult(
                        remote_id, False, "Tagesstand vor DeleteZeit ist nicht eindeutig; Löschlauf gestoppt.",
                    ))
                    halted = True
                    continue
                current = self.gateway.get_time_entry(remote_id)
            except MesserliWebError as exc:
                results.append(DeleteItemResult(remote_id, False, str(exc)))
                continue
            if self._delete_precondition_changed(preview, current):
                results.append(
                    DeleteItemResult(
                        remote_id,
                        False,
                        "Revision, Datum, Status oder Schutzstatus hat sich geändert.",
                    )
                )
                continue
            if (
                not current.delete_guards_complete
                or self._is_protected(current)
                or self._is_protected(before_by_id[remote_id])
            ):
                results.append(
                    DeleteItemResult(
                        remote_id,
                        False,
                        "Der Eintrag ist inzwischen geschützt oder seine Schutzfelder sind unvollständig.",
                    )
                )
                continue

            write_error = ""
            ambiguous = False
            try:
                self.gateway.delete_time(remote_id, day)
            except AmbiguousWriteError as exc:
                ambiguous = True
                write_error = str(exc)
            except MesserliWebError as exc:
                write_error = str(exc)

            try:
                day_after = self.gateway.get_day(day)
            except MesserliWebError as exc:
                results.append(
                    DeleteItemResult(
                        remote_id,
                        False,
                        "Der Tagesstand konnte nach DeleteZeit nicht geprüft werden: "
                        f"{exc}",
                    )
                )
                halted = True
                continue
            after_by_id = {entry.remote_id: entry for entry in day_after}
            other_before = {key: entry for key, entry in before_by_id.items() if key != remote_id}
            other_after = {key: entry for key, entry in after_by_id.items() if key != remote_id}
            if (
                len(after_by_id) != len(day_after)
                or other_before != other_after
                or (remote_id in after_by_id and after_by_id[remote_id] != before_by_id[remote_id])
            ):
                results.append(DeleteItemResult(
                    remote_id, False,
                    "Unerwartete Änderung des Tagesstands nach DeleteZeit; Löschlauf gestoppt. Bitte den Tag erneut prüfen.",
                ))
                halted = True
                continue
            still_present = any(
                entry.remote_id == remote_id for entry in day_after
            )
            if not still_present:
                self.state_service.remove_links_for_remote_id(remote_id)
                message = (
                    "Nach unklarer Antwort durch erneutes Lesen als gelöscht bestätigt."
                    if ambiguous or write_error
                    else "Gelöscht und durch erneutes Lesen bestätigt."
                )
                results.append(DeleteItemResult(remote_id, True, message))
            elif write_error:
                results.append(DeleteItemResult(remote_id, False, write_error))
                halted = True
            else:
                results.append(
                    DeleteItemResult(
                        remote_id,
                        False,
                        "Der Eintrag ist nach DeleteZeit weiterhin in ZERF vorhanden.",
                    )
                )
                halted = True

        return DeleteRunResult(day, tuple(results))

    def execute(
        self,
        plan: SyncPlan,
        *,
        confirmed_plan_id: str,
        approved_local_ids: set[str],
    ) -> SyncRunResult:
        if confirmed_plan_id != plan.plan_id:
            raise ValueError("Die bestätigte Vorschau ist nicht mehr aktuell.")
        if plan.writable_actions and not plan.write_contract_complete:
            raise RuntimeError(
                "ZERF lieferte ZeitpunkteingabeFormat oder "
                "ZeitdauereingabeFormat nicht; die Übertragung bleibt gesperrt."
            )
        results: list[SyncItemResult] = []
        halted = False
        for action in plan.actions:
            if action.kind not in {"create", "update"} or action.local_block_id not in approved_local_ids:
                continue
            desired = action.desired
            if desired is None:
                continue
            if halted:
                results.append(SyncItemResult(
                    action.local_block_id, False,
                    "Nicht ausgeführt: Der vorherige Schreibversuch konnte nicht sicher bestätigt werden.",
                ))
                continue

            current_day = self.gateway.get_day(plan.date)
            exact_before = next(
                (item for item in current_day if self._entries_equal(desired, item)), None
            )
            if exact_before is not None:
                self._save_verified_link(desired, exact_before)
                results.append(
                    SyncItemResult(action.local_block_id, True, "Bereits vorhanden; kein POST nötig.", exact_before.remote_id)
                )
                continue

            overlaps = [
                item for item in current_day
                if not (action.kind == "update" and item.remote_id == action.remote_id)
                and self._overlaps(desired, item)
            ]
            if overlaps:
                results.append(SyncItemResult(
                    action.local_block_id, False,
                    "Der aktuelle Tagesstand enthält eine Überschneidung; keine Übertragung.",
                ))
                continue

            if action.kind == "update":
                current = self.gateway.get_time_entry(action.remote_id or 0)
                if current.revision != action.remote_revision or self._is_protected(current):
                    results.append(
                        SyncItemResult(action.local_block_id, False, "Revision oder Schutzstatus hat sich geändert.", current.remote_id)
                    )
                    continue

            try:
                write_result = self.gateway.set_time(
                    self._set_time_payload(action, plan)
                )
                remote_id = write_result.remote_id
            except MesserliWebError:
                # A malformed/error response can follow an accepted write too.
                try:
                    reread = self.gateway.get_day(plan.date)
                except MesserliWebError:
                    reread = []
                candidates = [
                    item for item in reread if self._entries_equal(desired, item)
                    and (
                        item.remote_id == action.remote_id if action.kind == "update"
                        else item.remote_id not in {entry.remote_id for entry in current_day}
                    )
                ]
                if len(candidates) != 1:
                    results.append(
                        SyncItemResult(action.local_block_id, False, "Unklarer Serverausgang; kein eindeutiger Eintrag bestätigt. Weitere Übertragungen gestoppt.")
                    )
                    halted = True
                    continue
                recovered = candidates[0]
                self._save_verified_link(desired, recovered)
                results.append(
                    SyncItemResult(action.local_block_id, True, "Nach unklarer Antwort durch erneutes Lesen bestätigt.", recovered.remote_id)
                )
                continue

            try:
                day_after = self.gateway.get_day(plan.date)
                verified = self.gateway.get_time_entry(remote_id)
            except (MesserliWebError, ValueError):
                results.append(SyncItemResult(
                    action.local_block_id, False,
                    "Nachprüfung nach SetZeit fehlgeschlagen; weitere Übertragungen gestoppt.", remote_id,
                ))
                halted = True
                continue
            verified_in_day = next(
                (
                    item
                    for item in day_after
                    if item.remote_id == remote_id and self._entries_equal(desired, item)
                ),
                None,
            )
            if not self._entries_equal(desired, verified) or verified_in_day is None:
                results.append(
                    SyncItemResult(action.local_block_id, False, "ZERF-Eintrag konnte nach SetZeit nicht fachlich verifiziert werden.", remote_id)
                )
                halted = True
                continue
            self._save_verified_link(desired, verified_in_day)
            logger.info(
                "ZERF sync verified block_id=%s remote_id=%s date=%s",
                action.local_block_id,
                remote_id,
                plan.date,
            )
            results.append(
                SyncItemResult(action.local_block_id, True, "Angelegt und verifiziert." if action.kind == "create" else "Aktualisiert und verifiziert.", remote_id)
            )
        return SyncRunResult(plan.date, tuple(results))

    def _save_verified_link(
        self, desired: DesiredTimeEntry, remote: RemoteTimeEntry
    ) -> None:
        self.state_service.set_link(
            desired.local_block_id,
            SyncLink(
                remote_id=remote.remote_id,
                remote_revision=remote.revision,
                date=remote.date,
                last_payload_hash=desired_payload_hash(desired),
                last_remote_payload_hash=remote_payload_hash(remote),
            ),
        )
