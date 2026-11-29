from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from app.models.background_sync import BackgroundDayResult, BackgroundDayState
from app.models.time_block import TimeBlock
from app.services.sync_service import SyncService


logger = logging.getLogger(__name__)


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class BackgroundSyncStateService:
    """Atomic, credential-free persistence for background run status."""

    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / "sync" / "background_status.json"

    def load(self) -> dict[str, BackgroundDayState]:
        if not self.path.exists():
            return {}
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return {}
        raw_days = payload.get("days", {}) if isinstance(payload, dict) else {}
        if not isinstance(raw_days, dict):
            return {}
        states: dict[str, BackgroundDayState] = {}
        for day, raw_state in raw_days.items():
            if not isinstance(raw_state, dict):
                continue
            state = BackgroundDayState.from_dict({**raw_state, "day": str(day)})
            states[state.day] = state
        return states

    def get(self, day: str) -> BackgroundDayState | None:
        return self.load().get(day)

    def set(self, state: BackgroundDayState) -> None:
        states = self.load()
        states[state.day] = state
        payload = {
            "schema_version": 1,
            "days": {day: item.to_dict() for day, item in sorted(states.items())},
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".json.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
        temporary.replace(self.path)

    def mark_pending(self, day: str, local_ids: set[str]) -> BackgroundDayState:
        previous = self.get(day) or BackgroundDayState(day)
        state = replace(
            previous,
            status="pending",
            message="Wartet auf den nächsten Hintergrundlauf.",
            pending_local_ids=tuple(sorted(local_ids)),
        )
        self.set(state)
        return state

    def mark_retry(
        self, day: str, local_ids: set[str], message: str
    ) -> BackgroundDayState:
        previous = self.get(day) or BackgroundDayState(day)
        state = replace(
            previous,
            status="retry",
            last_attempt_at=_utc_now(),
            attempt_count=previous.attempt_count + 1,
            message=message,
            pending_local_ids=tuple(sorted(local_ids)),
        )
        self.set(state)
        return state


class BackgroundSyncService:
    """Runs only explicitly supplied local blocks through the normal sync service."""

    def __init__(
        self,
        sync_service: SyncService,
        state_service: BackgroundSyncStateService,
    ) -> None:
        self.sync_service = sync_service
        self.state_service = state_service

    def run_day(self, day: str, blocks: list[TimeBlock]) -> BackgroundDayResult:
        block_ids = {block.id for block in blocks}
        previous = self.state_service.get(day) or BackgroundDayState(day)
        started = replace(
            previous,
            status="running",
            last_attempt_at=_utc_now(),
            attempt_count=previous.attempt_count + 1,
            message="ZERF-Stand wird vor der Übertragung gelesen.",
            pending_local_ids=tuple(sorted(block_ids)),
        )
        self.state_service.set(started)

        try:
            inspection = self.sync_service.inspect(day, blocks)
        except Exception as exc:
            logger.warning(
                "Background sync read failed day=%s error_type=%s",
                day,
                type(exc).__name__,
            )
            return self._retry(
                started,
                "ZERF konnte nicht sicher gelesen werden. Der Tag bleibt für einen späteren Versuch vorgemerkt.",
                block_ids,
            )

        plan = inspection.sync_plan
        blockers = tuple(
            action
            for action in plan.actions
            if action.local_block_id in block_ids
            and action.kind in {"conflict", "protected", "error"}
        )
        if blockers:
            message = (
                f"{len(blockers)} Konflikt(e) erkannt. Für diesen Tag wurde nichts geschrieben."
            )
            state = replace(
                started,
                status="conflict",
                message=message,
                pending_local_ids=tuple(sorted(block_ids)),
            )
            self.state_service.set(state)
            logger.info("Background sync conflict day=%s count=%s", day, len(blockers))
            return BackgroundDayResult(day, "conflict", message)

        writable_ids = {
            action.local_block_id
            for action in plan.writable_actions
            if action.local_block_id in block_ids
        }
        if not writable_ids:
            return self._success(
                started,
                "ZERF ist für den freigegebenen Tag bereits aktuell.",
                status="current",
            )

        try:
            execution = self.sync_service.execute(
                plan,
                confirmed_plan_id=plan.plan_id,
                approved_local_ids=writable_ids,
            )
        except Exception as exc:
            logger.warning(
                "Background sync write orchestration failed day=%s error_type=%s",
                day,
                type(exc).__name__,
            )
            return self._retry(
                started,
                "Die Übertragung konnte nicht eindeutig abgeschlossen werden. Vor dem nächsten Versuch wird ZERF erneut gelesen.",
                writable_ids,
            )

        failed_ids = {item.local_block_id for item in execution.items if not item.success}
        if failed_ids:
            return self._retry(
                started,
                f"{len(failed_ids)} Eintrag/Einträge konnten nicht bestätigt werden. Der Lauf wird sicher wiederaufgenommen.",
                failed_ids,
                execution.items,
            )

        try:
            verification = self.sync_service.inspect(day, blocks).sync_plan
        except Exception as exc:
            logger.warning(
                "Background sync final read failed day=%s error_type=%s",
                day,
                type(exc).__name__,
            )
            return self._retry(
                started,
                "Die abschliessende Tagesprüfung ist fehlgeschlagen. Vor einer Wiederaufnahme wird ZERF erneut gelesen.",
                writable_ids,
                execution.items,
            )

        remaining = tuple(
            action
            for action in verification.actions
            if action.local_block_id in block_ids
            and action.kind in {"create", "update", "conflict", "protected", "error"}
        )
        if remaining:
            return self._retry(
                started,
                "Die Nachprüfung ist nicht vollständig sauber. Es erfolgen keine weiteren Schreibzugriffe bis zum nächsten Lauf.",
                {item.local_block_id for item in remaining},
                execution.items,
            )

        return self._success(
            started,
            f"{len(execution.items)} Eintrag/Einträge übertragen und erneut geprüft.",
            items=execution.items,
            status="succeeded",
        )

    def _success(
        self,
        started: BackgroundDayState,
        message: str,
        *,
        status: str,
        items=(),
    ) -> BackgroundDayResult:
        finished = replace(
            started,
            status=status,  # type: ignore[arg-type]
            last_success_at=_utc_now(),
            message=message,
            pending_local_ids=(),
        )
        self.state_service.set(finished)
        logger.info("Background sync complete day=%s status=%s", started.day, status)
        return BackgroundDayResult(started.day, finished.status, message, tuple(items))

    def _retry(
        self,
        started: BackgroundDayState,
        message: str,
        pending_ids: set[str],
        items=(),
    ) -> BackgroundDayResult:
        state = replace(
            started,
            status="retry",
            message=message,
            pending_local_ids=tuple(sorted(pending_ids)),
        )
        self.state_service.set(state)
        return BackgroundDayResult(started.day, "retry", message, tuple(items))
