from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from app.models.sync import SyncItemResult


BackgroundSyncStatus = Literal[
    "pending",
    "running",
    "current",
    "succeeded",
    "conflict",
    "retry",
]


@dataclass(frozen=True, slots=True)
class BackgroundDayState:
    day: str
    status: BackgroundSyncStatus = "pending"
    last_attempt_at: str = ""
    last_success_at: str = ""
    attempt_count: int = 0
    message: str = "Wartet auf den nächsten Hintergrundlauf."
    pending_local_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "day": self.day,
            "status": self.status,
            "last_attempt_at": self.last_attempt_at,
            "last_success_at": self.last_success_at,
            "attempt_count": self.attempt_count,
            "message": self.message,
            "pending_local_ids": list(self.pending_local_ids),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> "BackgroundDayState":
        allowed = {"pending", "running", "current", "succeeded", "conflict", "retry"}
        raw_status = str(payload.get("status", "pending"))
        status: BackgroundSyncStatus = (
            raw_status if raw_status in allowed else "pending"  # type: ignore[assignment]
        )
        raw_ids = payload.get("pending_local_ids", [])
        pending_ids = (
            tuple(str(item) for item in raw_ids)
            if isinstance(raw_ids, list)
            else ()
        )
        try:
            attempt_count = max(0, int(payload.get("attempt_count", 0)))
        except (TypeError, ValueError):
            attempt_count = 0
        return cls(
            day=str(payload.get("day", "")),
            status=status,
            last_attempt_at=str(payload.get("last_attempt_at", "")),
            last_success_at=str(payload.get("last_success_at", "")),
            attempt_count=attempt_count,
            message=str(payload.get("message", "")),
            pending_local_ids=pending_ids,
        )


@dataclass(frozen=True, slots=True)
class BackgroundDayResult:
    day: str
    status: BackgroundSyncStatus
    message: str
    items: tuple[SyncItemResult, ...] = field(default_factory=tuple)

    @property
    def successful(self) -> bool:
        return self.status in {"current", "succeeded"}


@dataclass(frozen=True, slots=True)
class BackgroundRunResult:
    days: tuple[BackgroundDayResult, ...] = field(default_factory=tuple)

    @property
    def successful_days(self) -> int:
        return sum(item.successful for item in self.days)
