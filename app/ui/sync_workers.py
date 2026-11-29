from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from PySide6.QtCore import QThread, Signal

from app.integrations.messerli_web.client import MesserliWebConfig, MesserliWebGateway
from app.models.sync import SyncPlan
from app.models.time_block import TimeBlock
from app.services.day_replace_service import (
    DayReplaceService,
    ReplacePreview,
    RevisionAwareGateway,
)
from app.services.expense_service import ExpenseAction, ExpenseResult, ExpenseService
from app.services.project_catalog_service import (
    ProjectCatalogStore,
    collect_project_catalog,
)
from app.services.sync_service import SyncService
from app.services.sync_state_service import SyncStateService

ZERF_BACKUP_DIR_NAME = "zerf-sicherungen"


@dataclass(frozen=True, slots=True)
class TransferPreview:
    """Vorschau für «Lokale Einträge übertragen» inkl. Mittagsspesen."""

    inspection: object
    expense_actions: tuple[ExpenseAction, ...] = ()


@dataclass(frozen=True, slots=True)
class TransferResult:
    run: object
    expense_results: tuple[ExpenseResult, ...] = ()

    @property
    def items(self):
        return getattr(self.run, "items", ())


def _plan_expenses(gateway, day, blocks, include, *, replace):
    from app.integrations.messerli_web.errors import MesserliWebError

    try:
        return ExpenseService(gateway).plan(day, blocks, include, replace=replace)
    except MesserliWebError as exc:
        return (ExpenseAction("conflict", f"Spesen konnten nicht gelesen werden: {exc}"),)


@contextmanager
def _logged_in_gateway(
    config: MesserliWebConfig, username: str, password: str
) -> Iterator[RevisionAwareGateway]:
    with MesserliWebGateway(config) as gateway:
        gateway.login(username, password)
        yield RevisionAwareGateway(gateway)


def _copy_blocks(blocks: list[TimeBlock]) -> list[TimeBlock]:
    return [TimeBlock.from_dict(block.to_dict()) for block in blocks]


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
    """Liest den ZERF-Tag und plant «Lokale Einträge übertragen» (nur ergänzen)."""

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
        include_lunch_expense: bool = False,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.username = username
        self.password = password
        self.day = day
        self.blocks = _copy_blocks(blocks)
        self.data_dir = Path(data_dir)
        self.include_lunch_expense = include_lunch_expense

    def run(self) -> None:
        try:
            with _logged_in_gateway(self.config, self.username, self.password) as gateway:
                service = SyncService(gateway, SyncStateService(self.data_dir))
                inspection = service.inspect(self.day, self.blocks)
                expenses = _plan_expenses(
                    gateway, self.day, self.blocks, self.include_lunch_expense, replace=False
                )
            self.completed.emit(TransferPreview(inspection, expenses))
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
        include_lunch_expense: bool = False,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.username = username
        self.password = password
        self.preview_plan = preview_plan
        self.blocks = _copy_blocks(blocks)
        self.data_dir = Path(data_dir)
        self.include_lunch_expense = include_lunch_expense

    def run(self) -> None:
        try:
            with _logged_in_gateway(self.config, self.username, self.password) as gateway:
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
                expense_results: tuple[ExpenseResult, ...] = ()
                if all(item.success for item in result.items):
                    actions = _plan_expenses(
                        gateway, self.preview_plan.date, self.blocks,
                        self.include_lunch_expense, replace=False,
                    )
                    expense_results = tuple(
                        ExpenseService(gateway).execute(self.preview_plan.date, actions)
                    ) + tuple(
                        ExpenseResult(False, action.reason)
                        for action in actions
                        if action.kind == "conflict"
                    )
            self.completed.emit(TransferResult(result, expense_results))
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.password = ""


class ReplacePreviewWorker(QThread):
    """Liest den ZERF-Tag und plant «In Webapp überschreiben» (nur lesend)."""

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
        include_lunch_expense: bool = False,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.username = username
        self.password = password
        self.day = day
        self.blocks = _copy_blocks(blocks)
        self.data_dir = Path(data_dir)
        self.include_lunch_expense = include_lunch_expense

    def run(self) -> None:
        try:
            with _logged_in_gateway(self.config, self.username, self.password) as gateway:
                service = DayReplaceService(
                    SyncService(gateway, SyncStateService(self.data_dir)),
                    self.data_dir / ZERF_BACKUP_DIR_NAME,
                )
                preview = service.preview(
                    self.day, self.blocks, self.include_lunch_expense
                )
            self.completed.emit(preview)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.password = ""


class ReplaceExecuteWorker(QThread):
    """Schreibt einen bestätigten «In Webapp überschreiben»-Plan."""

    is_write_operation = True
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        config: MesserliWebConfig,
        username: str,
        password: str,
        preview: ReplacePreview,
        blocks: list[TimeBlock],
        data_dir: Path,
        parent=None,
        include_lunch_expense: bool = False,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.username = username
        self.password = password
        self.preview = preview
        self.blocks = _copy_blocks(blocks)
        self.data_dir = Path(data_dir)
        self.include_lunch_expense = include_lunch_expense

    def run(self) -> None:
        try:
            with _logged_in_gateway(self.config, self.username, self.password) as gateway:
                service = DayReplaceService(
                    SyncService(gateway, SyncStateService(self.data_dir)),
                    self.data_dir / ZERF_BACKUP_DIR_NAME,
                )
                result = service.execute(
                    self.preview, self.blocks, self.include_lunch_expense
                )
            self.completed.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.password = ""


class ProjectCatalogWorker(QThread):
    """Lädt die Liste aller per Suche erreichbaren ZERF-Aufträge (nur lesend)
    und speichert sie lokal, wenn sie vollständig ist."""

    completed = Signal(object)
    failed = Signal(str)
    progress = Signal(str)

    def __init__(
        self,
        config: MesserliWebConfig,
        username: str,
        password: str,
        day: str,
        data_dir: Path,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.username = username
        self.password = password
        self.day = day
        self.data_dir = Path(data_dir)

    def _report(self, term: str, page: int, count: int) -> None:
        label = f"«{term}»" if term else "zuletzt verwendete"
        page_text = f", Seite {page}" if page else ""
        self.progress.emit(f"{count} Projekte gefunden … (Suche {label}{page_text})")

    def run(self) -> None:
        try:
            with MesserliWebGateway(self.config) as gateway:
                gateway.login(self.username, self.password)
                catalog = collect_project_catalog(
                    gateway,
                    self.day,
                    progress=self._report,
                    should_cancel=self.isInterruptionRequested,
                )
            if catalog.complete:
                ProjectCatalogStore(self.data_dir).save(catalog)
            self.completed.emit(catalog)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.password = ""
