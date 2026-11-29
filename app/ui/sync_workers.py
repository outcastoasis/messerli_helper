from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from app.integrations.messerli_web.client import MesserliWebConfig, MesserliWebGateway
from app.models.sync import (
    DayInspectionResult,
    DeleteExecutionResult,
    SyncPlan,
)
from app.models.background_sync import BackgroundDayResult, BackgroundRunResult
from app.models.time_block import TimeBlock
from app.services.background_sync_service import (
    BackgroundSyncService,
    BackgroundSyncStateService,
)
from app.services.sync_service import SyncService
from app.services.sync_state_service import SyncStateService
from app.storage.json_store import JsonStorage


class ConnectionTestWorker(QThread):
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        config: MesserliWebConfig,
        username: str,
        password: str,
        day: str,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.username = username
        self.password = password
        self.day = day

    def run(self) -> None:
        try:
            with MesserliWebGateway(self.config) as gateway:
                gateway.login(self.username, self.password)
                status = gateway.test_connection(self.day)
            self.completed.emit(status)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.password = ""


class SyncPlanWorker(QThread):
    is_write_operation = False
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        config: MesserliWebConfig,
        username: str,
        password: str,
        day: str,
        blocks: list[TimeBlock],
        data_dir: Path,
        parent=None,
        *,
        prepare_delete: bool = False,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.username = username
        self.password = password
        self.day = day
        self.blocks = [TimeBlock.from_dict(block.to_dict()) for block in blocks]
        self.data_dir = Path(data_dir)
        self.prepare_delete = prepare_delete

    def run(self) -> None:
        try:
            with MesserliWebGateway(self.config) as gateway:
                gateway.login(self.username, self.password)
                service = SyncService(gateway, SyncStateService(self.data_dir))
                inspection = service.inspect(self.day, self.blocks)
                if self.prepare_delete:
                    detailed_entries = []
                    for entry in inspection.remote_entries:
                        try:
                            detailed = gateway.get_time_entry(entry.remote_id)
                            if (
                                detailed.remote_id != entry.remote_id
                                or detailed.date != inspection.date
                            ):
                                raise RuntimeError(
                                    "ZERF lieferte abweichende Eintragsdetails."
                                )
                            if not detailed.delete_guards_complete:
                                raise RuntimeError(
                                    "ZERF lieferte Revision, Status oder Schutzfelder nicht vollständig."
                                )
                            if entry.locked or entry.read_only_message.strip() or (
                                entry.status.strip() and service._is_protected(entry)
                            ):
                                detailed = replace(
                                    detailed,
                                    locked=True,
                                    read_only_message=entry.read_only_message
                                    or "Der Eintrag ist in der Tagesliste geschützt.",
                                )
                        except Exception as exc:
                            detailed = replace(
                                entry,
                                locked=True,
                                read_only_message=(
                                    "Löschvorprüfung nicht möglich: " + str(exc)
                                ),
                            )
                        detailed_entries.append(detailed)
                    inspection = DayInspectionResult(
                        inspection.date,
                        tuple(detailed_entries),
                        inspection.day_context,
                        inspection.sync_plan,
                    )
            self.completed.emit(inspection)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.password = ""


class SyncExecuteWorker(QThread):
    is_write_operation = True
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        config: MesserliWebConfig,
        username: str,
        password: str,
        preview_plan: SyncPlan,
        blocks: list[TimeBlock],
        data_dir: Path,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.username = username
        self.password = password
        self.preview_plan = preview_plan
        self.blocks = [TimeBlock.from_dict(block.to_dict()) for block in blocks]
        self.data_dir = Path(data_dir)

    def run(self) -> None:
        try:
            with MesserliWebGateway(self.config) as gateway:
                gateway.login(self.username, self.password)
                service = SyncService(gateway, SyncStateService(self.data_dir))
                current_plan = service.plan(self.preview_plan.date, self.blocks)
                if current_plan.plan_id != self.preview_plan.plan_id:
                    raise RuntimeError(
                        "ZERF oder die lokalen Blöcke haben sich seit der Vorschau geändert. "
                        "Bitte eine neue Vorschau erstellen."
                    )
                result = service.execute(
                    current_plan,
                    confirmed_plan_id=self.preview_plan.plan_id,
                    approved_local_ids={
                        action.local_block_id
                        for action in current_plan.writable_actions
                    },
                )
            self.completed.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.password = ""


class SyncDeleteWorker(QThread):
    is_write_operation = True
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        config: MesserliWebConfig,
        username: str,
        password: str,
        inspection: DayInspectionResult,
        selected_remote_ids: set[int],
        blocks: list[TimeBlock],
        data_dir: Path,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.username = username
        self.password = password
        self.inspection = inspection
        self.selected_remote_ids = set(selected_remote_ids)
        self.blocks = [TimeBlock.from_dict(block.to_dict()) for block in blocks]
        self.data_dir = Path(data_dir)

    def run(self) -> None:
        try:
            with MesserliWebGateway(self.config) as gateway:
                gateway.login(self.username, self.password)
                service = SyncService(gateway, SyncStateService(self.data_dir))
                deletion = service.delete_selected(
                    self.inspection.date,
                    self.inspection.remote_entries,
                    self.selected_remote_ids,
                )
                try:
                    refreshed = service.inspect(
                        self.inspection.date, self.blocks
                    )
                    refresh_error = ""
                except Exception as exc:
                    refreshed = None
                    refresh_error = str(exc)
            self.completed.emit(
                DeleteExecutionResult(deletion, refreshed, refresh_error)
            )
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.password = ""


class BackgroundSyncWorker(QThread):
    """Processes explicitly enabled days without retaining credentials."""

    is_write_operation = True
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        config: MesserliWebConfig,
        username: str,
        password: str,
        enabled_days: list[tuple[str, list[TimeBlock]]],
        data_dir: Path,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.username = username
        self.password = password
        self.enabled_days = [
            (day, [TimeBlock.from_dict(block.to_dict()) for block in blocks])
            for day, blocks in enabled_days
        ]
        self.data_dir = Path(data_dir)

    def run(self) -> None:
        state_service = BackgroundSyncStateService(self.data_dir)
        try:
            with MesserliWebGateway(self.config) as gateway:
                gateway.login(self.username, self.password)
                background = BackgroundSyncService(
                    SyncService(gateway, SyncStateService(self.data_dir)),
                    state_service,
                )
                results: list[BackgroundDayResult] = []
                storage = JsonStorage(self.data_dir)
                for day, blocks in self.enabled_days:
                    current_blocks = storage.load_day(day)
                    if [item.to_dict() for item in current_blocks] != [
                        item.to_dict() for item in blocks
                    ]:
                        message = (
                            "Die lokalen Blöcke wurden während des Starts geändert. "
                            "Für diesen Tag wurde nichts geschrieben."
                        )
                        state_service.mark_retry(
                            day, {block.id for block in current_blocks}, message
                        )
                        results.append(
                            BackgroundDayResult(day, "retry", message)
                        )
                        continue
                    results.append(background.run_day(day, blocks))
            self.completed.emit(BackgroundRunResult(tuple(results)))
        except Exception:
            message = (
                "Die Hintergrundverbindung ist fehlgeschlagen. Alle freigegebenen "
                "Tage bleiben vorgemerkt und werden später erneut gelesen."
            )
            for day, blocks in self.enabled_days:
                state_service.mark_retry(day, {block.id for block in blocks}, message)
            self.failed.emit(message)
        finally:
            self.password = ""
