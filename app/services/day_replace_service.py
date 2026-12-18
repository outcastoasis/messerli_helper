"""«In Webapp überschreiben»: einen ZERF-Tag an den Messerli Helper angleichen.

Ablauf (immer genau ein Tag):

1. ``preview`` liest den ZERF-Tag (nur lesend) und plant, was passiert:
   - fachlich gleicher Eintrag            -> bleibt
   - offener Eintrag mit gleicher Von/Bis -> wird überschrieben (Recid bleibt)
   - übrige offene ZERF-Einträge          -> werden gelöscht
   - fehlende Helper-Blöcke               -> werden angelegt
   - gesperrte/genehmigte ZERF-Einträge werden nie verändert.
2. ``execute`` liest den Tag erneut und schreibt nur, wenn ZERF und Helper noch
   exakt der bestätigten Vorschau entsprechen. Vor dem ersten Schreibzugriff
   wird der ZERF-Tagesbestand als JSON gesichert. Danach wird der Tag erneut
   gelesen und geprüft.

Lokale Helper-Daten (Zeitblöcke, Projektvorlagen) werden hier nur gelesen.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from app.constants import BLOCK_TYPE_BREAK
from app.integrations.messerli_web.errors import (
    ApiContractError,
    CostTypeResolutionError,
    MesserliWebError,
    ProjectResolutionError,
)
from app.integrations.messerli_web.mapper import (
    normalize_cost_type_code,
    normalize_project_number,
)
from app.integrations.messerli_web.models import RemoteProject, RemoteTimeEntry
from app.models.sync import (
    DayInspectionResult,
    DeleteItemResult,
    DesiredTimeEntry,
    SyncAction,
    SyncItemResult,
    SyncPlan,
)
from app.models.time_block import TimeBlock
from app.services.expense_service import (
    ExpenseAction,
    ExpenseResult,
    ExpenseService,
)
from app.services.sync_service import SyncService, _canonical_hash

logger = logging.getLogger(__name__)

WITHOUT_PROJECT_LABELS = {"[ohne auftrag]", "ohne auftrag", "[kein auftrag]"}


class RevisionAwareGateway:
    """Proxy um das ZERF-Gateway, das bekannte Eigenheiten der Tagesliste ausgleicht.

    - Die Tagesliste liefert keine RevisionCount: jede Zeile wird per GetZeit mit
      Revision, Status, Sperre und ReadOnlyMessage angereichert.
    - Die Tagesliste nennt Pausen "[ohne Auftrag]": fachlich ist das eine leere
      Auftragsnummer.
    Alle übrigen Methoden werden unverändert durchgereicht.
    """

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    @staticmethod
    def _normalize(entry: RemoteTimeEntry) -> RemoteTimeEntry:
        number = normalize_project_number(entry.project_number).casefold()
        if number in WITHOUT_PROJECT_LABELS:
            return replace(entry, project_number="", project_recid=None)
        return entry

    def get_time_entry(self, remote_id: int) -> RemoteTimeEntry:
        return self._normalize(self.inner.get_time_entry(remote_id))

    def get_day(self, day: str) -> list[RemoteTimeEntry]:
        listed = [self._normalize(entry) for entry in self.inner.get_day(day)]
        ids = [entry.remote_id for entry in listed]
        if len(ids) != len(set(ids)):
            raise ApiContractError("Die ZERF-Tagesliste enthält doppelte Recids.")
        result: list[RemoteTimeEntry] = []
        for entry in listed:
            detail = self.get_time_entry(entry.remote_id)
            if (detail.remote_id, detail.date, detail.start_time, detail.end_time) != (
                entry.remote_id,
                entry.date,
                entry.start_time,
                entry.end_time,
            ):
                raise ApiContractError(
                    f"Tagesliste und GetZeit widersprechen sich für Recid {entry.remote_id}."
                )
            result.append(
                replace(
                    entry,
                    revision=detail.revision,
                    project_recid=entry.project_recid or detail.project_recid,
                    cost_type_key=entry.cost_type_key or detail.cost_type_key,
                    status=detail.status or entry.status,
                    locked=detail.locked or entry.locked,
                    read_only_message=detail.read_only_message
                    or entry.read_only_message,
                    delete_guards_complete=detail.delete_guards_complete,
                    raw={"liste": entry.raw, "detail": detail.raw},
                )
            )
        return result


def _has_raw_revision(entry: RemoteTimeEntry) -> bool:
    return any(
        str(key).casefold() in {"revisioncount", "revision"} for key in (entry.raw or {})
    )


def day_snapshot_hash(entries: tuple[RemoteTimeEntry, ...] | list[RemoteTimeEntry]) -> str:
    """Fingerabdruck des ZERF-Tagesbestands, um Änderungen seit der Vorschau zu erkennen."""
    return _canonical_hash(
        {
            "entries": [
                {
                    "recid": entry.remote_id,
                    "revision": entry.revision,
                    "von": entry.start_time,
                    "bis": entry.end_time,
                    "auftrag": entry.project_number,
                    "kostenart": entry.cost_type_code,
                    "bemerkung": entry.comment,
                    "status": entry.status,
                    "gesperrt": entry.locked,
                }
                for entry in sorted(entries, key=lambda item: item.remote_id)
            ]
        }
    )


@dataclass(frozen=True, slots=True)
class ReplacePreview:
    """Was «In Webapp überschreiben» für einen Tag tun würde."""

    inspection: DayInspectionResult
    deletes: tuple[RemoteTimeEntry, ...]
    kept_protected: tuple[RemoteTimeEntry, ...]
    snapshot_hash: str
    expense_actions: tuple[ExpenseAction, ...] = ()

    @property
    def date(self) -> str:
        return self.inspection.date

    @property
    def plan(self) -> SyncPlan:
        return self.inspection.sync_plan

    @property
    def blocking_actions(self) -> tuple[SyncAction, ...]:
        return tuple(
            action
            for action in self.plan.actions
            if action.kind in {"conflict", "protected", "error"}
        )

    @property
    def has_changes(self) -> bool:
        return bool(
            self.deletes
            or self.plan.writable_actions
            or any(action.is_change for action in self.expense_actions)
        )

    @property
    def expense_fingerprint(self) -> tuple:
        return tuple(
            (
                action.kind,
                action.remote.remote_id if action.remote else None,
                action.remote.revision if action.remote else None,
                (action.desired.project_recid, action.desired.cost_type_key, action.desired.amount)
                if action.desired
                else None,
            )
            for action in self.expense_actions
        )

    @property
    def can_execute(self) -> bool:
        if self.blocking_actions or not self.has_changes:
            return False
        if self.plan.writable_actions and not self.plan.write_contract_complete:
            return False
        return True


@dataclass(frozen=True, slots=True)
class ReplaceResult:
    date: str
    deletions: tuple[DeleteItemResult, ...] = ()
    writes: tuple[SyncItemResult, ...] = ()
    unconfirmed_blocks: tuple[str, ...] = ()
    unexpected_entries: tuple[RemoteTimeEntry, ...] = ()
    backup_path: str = ""
    message: str = ""
    remaining_entries: tuple[RemoteTimeEntry, ...] = field(default_factory=tuple)
    expense_results: tuple[ExpenseResult, ...] = ()

    @property
    def verified(self) -> bool:
        return (
            not self.message
            and all(item.success for item in self.deletions)
            and all(item.success for item in self.writes)
            and not self.unconfirmed_blocks
            and not self.unexpected_entries
            and all(item.success for item in self.expense_results)
        )


class DayReplaceError(RuntimeError):
    """Abbruch vor dem ersten Schreibzugriff; in ZERF wurde nichts verändert."""


class DayReplaceService:
    def __init__(self, sync_service: SyncService, backup_dir: Path) -> None:
        self.sync = sync_service
        self.backup_dir = Path(backup_dir)

    @property
    def gateway(self) -> Any:
        return self.sync.gateway

    # ------------------------------------------------------------------ Vorschau
    def preview(
        self, day: str, blocks: list[TimeBlock], include_lunch_expense: bool = False
    ) -> ReplacePreview:
        service = self.sync
        remote = sorted(
            self.gateway.get_day(day),
            key=lambda entry: (entry.start_time, entry.end_time, entry.remote_id),
        )
        context = self.gateway.get_day_context(day)
        project_cache: dict[str, RemoteProject | None] = {}
        for project in context.projects:
            number = normalize_project_number(project.number).casefold()
            if number:
                project_cache[number] = None if number in project_cache else project
        cost_cache = {None: list(context.cost_types)} if context.cost_types else {}

        actions: list[SyncAction] = []
        resolved: list[tuple[TimeBlock, DesiredTimeEntry]] = []
        for block in sorted(blocks, key=lambda item: item.sort_key()):
            if block.date != day:
                actions.append(
                    SyncAction(
                        "error",
                        block.id,
                        "Lokaler Block gehört zu einem anderen Tag.",
                        desired=service._unresolved_desired(block),
                    )
                )
                continue
            try:
                desired, _ = service._resolve_desired(block, project_cache, cost_cache)
            except (ProjectResolutionError, CostTypeResolutionError, ValueError) as exc:
                actions.append(
                    SyncAction(
                        "conflict", block.id, str(exc), desired=service._unresolved_desired(block)
                    )
                )
                continue
            except MesserliWebError as exc:
                actions.append(
                    SyncAction(
                        "error", block.id, str(exc), desired=service._unresolved_desired(block)
                    )
                )
                continue
            resolved.append((block, desired))

        used: set[int] = set()
        open_blocks: list[tuple[TimeBlock, DesiredTimeEntry]] = []
        # 1. Fachlich gleicher Eintrag bleibt stehen.
        for block, desired in resolved:
            match = next(
                (
                    entry
                    for entry in remote
                    if entry.remote_id not in used
                    and (
                        service._entries_equal(desired, entry)
                        or self._is_break_match(block, desired, entry)
                    )
                ),
                None,
            )
            if match is None:
                open_blocks.append((block, desired))
                continue
            used.add(match.remote_id)
            actions.append(
                SyncAction(
                    "already_present",
                    block.id,
                    "Gleicher Eintrag ist in ZERF bereits vorhanden.",
                    match.remote_id,
                    match.revision,
                    desired,
                )
            )

        # 2. Offener Eintrag mit gleicher Von/Bis-Zeit wird überschrieben.
        rest: list[tuple[TimeBlock, DesiredTimeEntry]] = []
        for block, desired in open_blocks:
            match = next(
                (
                    entry
                    for entry in remote
                    if entry.remote_id not in used
                    and not service._is_protected(entry)
                    and entry.start_time == desired.start_time
                    and entry.end_time == desired.end_time
                ),
                None,
            )
            if match is None:
                rest.append((block, desired))
                continue
            used.add(match.remote_id)
            actions.append(
                SyncAction(
                    "update",
                    block.id,
                    "Vorhandener ZERF-Eintrag gleicher Zeit wird überschrieben.",
                    match.remote_id,
                    match.revision,
                    desired,
                )
            )

        leftover = [entry for entry in remote if entry.remote_id not in used]
        kept = [entry for entry in leftover if service._is_protected(entry)]
        deletes = [entry for entry in leftover if not service._is_protected(entry)]

        # 3. Übrige Blöcke werden angelegt, ausser ein gesperrter Eintrag liegt im Weg.
        for block, desired in rest:
            blocker = next(
                (entry for entry in kept if service._overlaps(desired, entry)), None
            )
            if blocker is not None:
                actions.append(
                    SyncAction(
                        "protected",
                        block.id,
                        "Überschneidet einen gesperrten ZERF-Eintrag, der nicht "
                        "gelöscht werden darf.",
                        blocker.remote_id,
                        blocker.revision,
                        desired,
                    )
                )
            else:
                actions.append(
                    SyncAction("create", block.id, "Wird neu angelegt.", desired=desired)
                )

        actions.sort(
            key=lambda action: (
                action.desired.start_time if action.desired else "99:99",
                action.local_block_id,
            )
        )
        plan_id = _canonical_hash(
            {
                "date": day,
                "modus": "ueberschreiben",
                "actions": [
                    {
                        "kind": action.kind,
                        "local": action.local_block_id,
                        "remote": action.remote_id,
                        "revision": action.remote_revision,
                        "desired": asdict(action.desired) if action.desired else None,
                    }
                    for action in actions
                ],
                "loeschen": [[entry.remote_id, entry.revision] for entry in deletes],
            }
        )
        plan = SyncPlan(
            day,
            tuple(actions),
            plan_id,
            (),
            context.time_input_format,
            context.duration_input_format,
        )
        inspection = DayInspectionResult(day, tuple(remote), context, plan)
        try:
            expense_actions = ExpenseService(self.gateway).plan(
                day, blocks, include_lunch_expense, replace=True
            )
        except MesserliWebError as exc:
            expense_actions = (
                ExpenseAction("conflict", f"Spesen konnten nicht gelesen werden: {exc}"),
            )
        return ReplacePreview(
            expense_actions=expense_actions,
            inspection=inspection,
            deletes=tuple(deletes),
            kept_protected=tuple(kept),
            snapshot_hash=day_snapshot_hash(remote),
        )

    @staticmethod
    def _is_break_match(
        block: TimeBlock, desired: DesiredTimeEntry, remote: RemoteTimeEntry
    ) -> bool:
        """Eine vorhandene Pause gleicher Zeit gilt als vorhanden, auch mit anderer Bemerkung."""
        return (
            block.block_type == BLOCK_TYPE_BREAK
            and remote.start_time == desired.start_time
            and remote.end_time == desired.end_time
            and normalize_cost_type_code(remote.cost_type_code).casefold() == "p"
        )

    # --------------------------------------------------------------- Ausführung
    def execute(
        self,
        approved: ReplacePreview,
        blocks: list[TimeBlock],
        include_lunch_expense: bool = False,
    ) -> ReplaceResult:
        day = approved.date
        if not approved.can_execute:
            raise DayReplaceError(
                "Die Vorschau enthält Konflikte oder keine Änderungen; nichts geschrieben."
            )
        current = self.preview(day, blocks, include_lunch_expense)
        if (
            current.plan.plan_id != approved.plan.plan_id
            or current.expense_fingerprint != approved.expense_fingerprint
            or current.snapshot_hash != approved.snapshot_hash
        ):
            raise DayReplaceError(
                "ZERF oder der Helper-Tag hat sich seit der Vorschau geändert. "
                "Es wurde nichts geschrieben – bitte erneut „In Webapp überschreiben“ wählen."
            )
        if (current.plan.time_input_format, current.plan.duration_input_format) != (
            approved.plan.time_input_format,
            approved.plan.duration_input_format,
        ):
            raise DayReplaceError("Das Zeitformat der Webapp hat sich geändert; nichts geschrieben.")
        if not current.can_execute:
            raise DayReplaceError("Der Plan enthält Konflikte; nichts geschrieben.")

        plan = current.plan
        for action in plan.writable_actions:
            if action.kind != "update":
                continue
            entry = self.gateway.get_time_entry(action.remote_id or 0)
            if not _has_raw_revision(entry) or not entry.delete_guards_complete:
                raise DayReplaceError(
                    f"Recid {action.remote_id}: Revision oder Schutzfelder unvollständig; "
                    "nichts geschrieben."
                )

        backup_path = ""
        if current.deletes or any(action.kind == "update" for action in plan.actions):
            backup_path = str(self._write_backup(current))

        deletion_items: tuple[DeleteItemResult, ...] = ()
        if current.deletes:
            deletion = self.sync.delete_selected(
                day,
                current.inspection.remote_entries,
                {entry.remote_id for entry in current.deletes},
            )
            deletion_items = deletion.items
            if not all(item.success for item in deletion_items):
                remaining = self._safe_read(day)
                return ReplaceResult(
                    day,
                    deletions=deletion_items,
                    backup_path=backup_path,
                    message=(
                        "Nicht alle Löschungen konnten bestätigt werden. Es wurde nichts "
                        "angelegt oder überschrieben. Bitte den Tag erneut überschreiben."
                    ),
                    remaining_entries=tuple(remaining),
                )

        run = self.sync.execute(
            plan,
            confirmed_plan_id=plan.plan_id,
            approved_local_ids={action.local_block_id for action in plan.writable_actions},
        )
        after = self._safe_read(day)
        missing, unexpected = self._verify(current, after)
        expense_results: tuple[ExpenseResult, ...] = ()
        if all(item.success for item in run.items):
            expense_results = tuple(
                ExpenseService(self.gateway).execute(day, current.expense_actions)
            )
        elif any(action.is_change for action in current.expense_actions):
            expense_results = (
                ExpenseResult(
                    False,
                    "Mittagsspesen nicht übertragen, weil nicht alle Zeiteinträge "
                    "bestätigt werden konnten.",
                ),
            )
        logger.info(
            "ZERF day replaced date=%s deleted=%s written=%s expenses=%s verified=%s",
            day,
            sum(item.success for item in deletion_items),
            sum(item.success for item in run.items),
            sum(item.success for item in expense_results),
            not missing and not unexpected,
        )
        return ReplaceResult(
            day,
            deletions=deletion_items,
            writes=run.items,
            unconfirmed_blocks=tuple(missing),
            unexpected_entries=tuple(unexpected),
            backup_path=backup_path,
            remaining_entries=tuple(after),
            expense_results=expense_results,
        )

    def _safe_read(self, day: str) -> list[RemoteTimeEntry]:
        try:
            return list(self.gateway.get_day(day))
        except MesserliWebError:
            return []

    def _verify(
        self, preview: ReplacePreview, after: list[RemoteTimeEntry]
    ) -> tuple[list[str], list[RemoteTimeEntry]]:
        service = self.sync
        plan = preview.plan

        def confirmed(action: SyncAction) -> bool:
            desired = action.desired
            if desired is None:
                return False
            if action.kind == "already_present" and action.remote_id is not None:
                return any(
                    entry.remote_id == action.remote_id
                    and entry.start_time == desired.start_time
                    and entry.end_time == desired.end_time
                    and entry.cost_type_code.casefold() == desired.cost_type_code.casefold()
                    for entry in after
                )
            return any(service._entries_equal(desired, entry) for entry in after)

        relevant = [
            action
            for action in plan.actions
            if action.kind in {"create", "update", "already_present"}
        ]
        missing = sorted(action.local_block_id for action in relevant if not confirmed(action))

        expected_ids = {entry.remote_id for entry in preview.kept_protected}
        for action in relevant:
            if action.desired is None:
                continue
            hit = next(
                (
                    entry
                    for entry in after
                    if entry.remote_id not in expected_ids
                    and (
                        entry.remote_id == action.remote_id
                        if action.kind == "already_present"
                        else service._entries_equal(action.desired, entry)
                    )
                ),
                None,
            )
            if hit is not None:
                expected_ids.add(hit.remote_id)
        unexpected = [entry for entry in after if entry.remote_id not in expected_ids]
        return missing, unexpected

    def _write_backup(self, preview: ReplacePreview) -> Path:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        target = self.backup_dir / f"{preview.date}_sicherung_{stamp}.json"
        payload = {
            "date": preview.date,
            "grund": "vor «In Webapp überschreiben»",
            "plan_id": preview.plan.plan_id,
            "bestand_zerf": [
                {
                    "recid": entry.remote_id,
                    "revision": entry.revision,
                    "von": entry.start_time,
                    "bis": entry.end_time,
                    "auftrag": entry.project_number,
                    "kostenart": entry.cost_type_code,
                    "bemerkung": entry.comment,
                    "status": entry.status,
                    "gesperrt": entry.locked,
                }
                for entry in preview.inspection.remote_entries
            ],
            "rohdaten": {
                str(entry.remote_id): entry.raw for entry in preview.inspection.remote_entries
            },
        }
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
        return target
