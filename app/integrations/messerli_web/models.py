from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class RemoteCostType:
    key: str
    code: str
    name: str
    is_available: bool = True
    is_regie: bool = False

    @property
    def display_text(self) -> str:
        return self.name or self.code


@dataclass(frozen=True, slots=True)
class RemoteProject:
    recid: int
    number: str
    name: str = ""
    customer: str = ""

    @property
    def display_text(self) -> str:
        if not self.name:
            return self.number
        if self.name.startswith(self.number):
            return self.name
        return f"{self.number}: {self.name}"


@dataclass(frozen=True, slots=True)
class RemoteTimeEntry:
    remote_id: int
    revision: int
    date: str
    start_time: str
    end_time: str
    project_recid: int | None = None
    project_number: str = ""
    cost_type_key: str = ""
    cost_type_code: str = ""
    comment: str = ""
    status: str = ""
    locked: bool = False
    read_only_message: str = ""
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)
    project_name: str = ""
    cost_type_name: str = ""
    delete_guards_complete: bool = False

    @property
    def project_display(self) -> str:
        if not self.project_number:
            return "—"
        if not self.project_name:
            return self.project_number
        if self.project_name.startswith(self.project_number):
            return self.project_name
        return f"{self.project_number}: {self.project_name}"

    @property
    def cost_type_display(self) -> str:
        return self.cost_type_name or self.cost_type_code or "—"


@dataclass(frozen=True, slots=True)
class RemoteDayContext:
    date: str
    projects: tuple[RemoteProject, ...] = ()
    cost_types: tuple[RemoteCostType, ...] = ()
    time_input_format: int | None = None
    duration_input_format: int | None = None


@dataclass(frozen=True, slots=True)
class SetTimeResult:
    remote_id: int
    revision: int
    error_message: str = ""


@dataclass(frozen=True, slots=True)
class ConnectionStatus:
    reachable: bool
    certificate_mode: str
    certificate_verified: bool
    authenticated: bool
    username: str = ""
    message: str = ""


@dataclass(frozen=True, slots=True)
class RemoteExpense:
    """Eine Spese in ZERF (Bereich «Spesen», getrennt von den Zeiteinträgen)."""

    remote_id: int
    revision: int
    date: str
    project_recid: int | None = None
    project_number: str = ""
    cost_type_key: str = ""
    cost_type_code: str = ""
    quantity: float = 0.0
    rate: float = 0.0
    amount: float = 0.0
    comment: str = ""
    status: str = ""
    locked: bool = False
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)
    project_name: str = ""
    cost_type_name: str = ""

    @property
    def project_display(self) -> str:
        if not self.project_number:
            return "—"
        if self.project_name and not self.project_name.startswith(self.project_number):
            return f"{self.project_number}: {self.project_name}"
        return self.project_name or self.project_number
