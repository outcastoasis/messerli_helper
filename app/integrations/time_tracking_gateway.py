from __future__ import annotations

from typing import Any, Protocol

from app.integrations.messerli_web.models import (
    ConnectionStatus,
    RemoteCostType,
    RemoteDayContext,
    RemoteProject,
    RemoteTimeEntry,
    SetTimeResult,
)


class TimeTrackingGateway(Protocol):
    """UI-independent contract used by the synchronization service."""

    def login(self, username: str, password: str) -> ConnectionStatus: ...

    def get_day(self, day: str) -> list[RemoteTimeEntry]: ...

    def get_time_entry(self, remote_id: int) -> RemoteTimeEntry: ...

    def get_day_context(self, day: str) -> RemoteDayContext: ...

    def get_projects(self, day: str) -> list[RemoteProject]: ...

    def resolve_project(self, day: str, project_number: str) -> RemoteProject: ...

    def get_cost_types(
        self, day: str, project_recid: int | None
    ) -> list[RemoteCostType]: ...

    def set_time(self, payload: dict[str, Any]) -> SetTimeResult: ...

    def delete_time(self, remote_id: int, day: str) -> None: ...
