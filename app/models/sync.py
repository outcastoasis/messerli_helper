from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from app.integrations.messerli_web.models import (
    RemoteCostType,
    RemoteDayContext,
    RemoteTimeEntry,
)


SyncActionKind = Literal[
    "already_present",
    "create",
    "update",
    "conflict",
    "protected",
    "error",
    "delete_proposal",
]


@dataclass(frozen=True, slots=True)
class DesiredTimeEntry:
    local_block_id: str
    date: str
    start_time: str
    end_time: str
    project_recid: int | None
    project_number: str
    cost_type_key: str
    cost_type_code: str
    comment: str


@dataclass(frozen=True, slots=True)
class SyncAction:
    kind: SyncActionKind
    local_block_id: str
    reason: str
    remote_id: int | None = None
    remote_revision: int | None = None
    desired: DesiredTimeEntry | None = None

    @property
    def display_state(self) -> str:
        return {
            "already_present": "bereits vorhanden",
            "create": "wird angelegt",
            "update": "wird aktualisiert",
            "conflict": "Konflikt",
            "protected": "gesperrt",
            "error": "Fehler",
            "delete_proposal": "Löschvorschlag",
        }[self.kind]


@dataclass(frozen=True, slots=True)
class SyncPlan:
    date: str
    actions: tuple[SyncAction, ...]
    plan_id: str
    available_cost_types: tuple[RemoteCostType, ...] = ()
    time_input_format: int | None = None
    duration_input_format: int | None = None

    @property
    def writable_actions(self) -> tuple[SyncAction, ...]:
        return tuple(action for action in self.actions if action.kind in {"create", "update"})

    @property
    def has_conflicts(self) -> bool:
        return any(action.kind in {"conflict", "protected", "error"} for action in self.actions)

    @property
    def write_contract_complete(self) -> bool:
        return (
            self.time_input_format is not None
            and self.duration_input_format is not None
        )


@dataclass(frozen=True, slots=True)
class DayInspectionResult:
    """Read-only server snapshot plus a separate local synchronization plan."""

    date: str
    remote_entries: tuple[RemoteTimeEntry, ...]
    day_context: RemoteDayContext
    sync_plan: SyncPlan


@dataclass(frozen=True, slots=True)
class SyncItemResult:
    local_block_id: str
    success: bool
    message: str
    remote_id: int | None = None


@dataclass(frozen=True, slots=True)
class SyncRunResult:
    date: str
    items: tuple[SyncItemResult, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class DeleteItemResult:
    remote_id: int
    success: bool
    message: str


@dataclass(frozen=True, slots=True)
class DeleteRunResult:
    date: str
    items: tuple[DeleteItemResult, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class DeleteExecutionResult:
    deletion: DeleteRunResult
    inspection: DayInspectionResult | None
    refresh_error: str = ""
