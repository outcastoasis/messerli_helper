"""Mittagsspesen in der ZERF-Webapp (Bereich «Spesen»).

Der Helper verwaltet nur die Mittagsspese (Spesenart 52). Andere Spesen
(z.B. Frühstück, Abendessen) werden nie angefasst.

Vorlage (von Hand in ZERF erfasst): Auftrag = Projekt, Spesenart
«52 : Mittagessen (REB)», Menge 1 × Ansatz (z.B. 16.00 Fr.), Bemerkung «Mittag».
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

from app.constants import BLOCK_TYPE_BREAK, BLOCK_TYPE_WORK
from app.integrations.messerli_web.errors import (
    AmbiguousWriteError,
    MesserliWebError,
)
from app.integrations.messerli_web.mapper import (
    normalize_cost_type_code,
    normalize_project_number,
)
from app.integrations.messerli_web.models import RemoteExpense
from app.models.time_block import TimeBlock

logger = logging.getLogger(__name__)

LUNCH_EXPENSE_CODE = "52"
LUNCH_EXPENSE_COMMENT = "Mittag"
LUNCH_EXPENSE_QUANTITY = 1.0
DRIVE_REMARK = "Fahrt"
OPEN_STATUSES = {"", "OFFEN", "STATUS_OFFEN", "OPEN"}

ExpenseActionKind = Literal["keep", "create", "update", "delete", "conflict", "locked"]


@dataclass(frozen=True, slots=True)
class DesiredExpense:
    date: str
    project_number: str
    project_recid: int
    cost_type_key: str
    cost_type_name: str
    quantity: float
    rate: float

    @property
    def amount(self) -> float:
        # Wie im ZERF-Webclient: Menge × Faktor, auf 5 Rappen gerundet.
        return round(round(self.quantity * self.rate / 0.05) * 0.05, 2)


@dataclass(frozen=True, slots=True)
class ExpenseAction:
    kind: ExpenseActionKind
    reason: str
    desired: DesiredExpense | None = None
    remote: RemoteExpense | None = None

    @property
    def is_change(self) -> bool:
        return self.kind in {"create", "update", "delete"}

    def summary(self) -> str:
        if self.desired is not None:
            return (
                f"Mittagsspesen {self.desired.amount:.2f} Fr. auf {self.desired.project_number}"
            )
        if self.remote is not None:
            return (
                f"Mittagsspesen {self.remote.amount:.2f} Fr. auf "
                f"{self.remote.project_number or '—'}"
            )
        return "Mittagsspesen"


@dataclass(frozen=True, slots=True)
class ExpenseResult:
    success: bool
    message: str


def lunch_expense_project(blocks: list[TimeBlock]) -> str | None:
    """Projekt für die Mittagsspese.

    1. Projekt der längsten Fahrt des Tages (die Fahrt ist der Grund für die Spesen),
    2. sonst das Projekt direkt vor der Mittagspause,
    3. sonst das Projekt direkt nach der Mittagspause.
    """
    work = [
        block
        for block in blocks
        if block.block_type == BLOCK_TYPE_WORK and block.project_number.strip()
    ]
    drives = [block for block in work if block.remark == DRIVE_REMARK]
    if drives:
        longest = max(drives, key=lambda block: (block.duration_minutes, -block.start_minutes))
        return longest.project_number.strip()
    breaks = sorted(
        (block for block in blocks if block.block_type == BLOCK_TYPE_BREAK),
        key=lambda block: block.start_minutes,
    )
    if breaks:
        lunch = breaks[0]
        before = [block for block in work if block.end_minutes <= lunch.start_minutes]
        if before:
            return max(before, key=lambda block: block.end_minutes).project_number.strip()
        after = [block for block in work if block.start_minutes >= lunch.end_minutes]
        if after:
            return min(after, key=lambda block: block.start_minutes).project_number.strip()
    return work[0].project_number.strip() if work else None


def is_lunch_expense(expense: RemoteExpense) -> bool:
    return normalize_cost_type_code(expense.cost_type_code) == LUNCH_EXPENSE_CODE


def is_protected_expense(expense: RemoteExpense) -> bool:
    return expense.locked or expense.status.strip().upper() not in OPEN_STATUSES


def _same(desired: DesiredExpense, remote: RemoteExpense) -> bool:
    return (
        remote.project_recid == desired.project_recid
        and remote.cost_type_key == desired.cost_type_key
        and abs(remote.quantity - desired.quantity) < 0.001
        and abs(remote.amount - desired.amount) < 0.001
    )


class ExpenseService:
    def __init__(self, gateway: Any) -> None:
        self.gateway = gateway

    # ---------------------------------------------------------------- Planen
    def desired_lunch_expense(
        self, day: str, blocks: list[TimeBlock], known_rate: float | None = None
    ) -> tuple[DesiredExpense | None, str]:
        project_number = lunch_expense_project(blocks)
        if not project_number:
            return None, "Kein Projekt für die Mittagsspesen gefunden (keine Arbeitseinträge)."
        try:
            project = self.gateway.resolve_project(day, project_number)
            cost_types, _info = self.gateway.get_expense_cost_types(day, project.recid)
        except MesserliWebError as exc:
            return None, f"Mittagsspesen: {exc}"
        matches = [
            item
            for item in cost_types
            if normalize_cost_type_code(item.code) == LUNCH_EXPENSE_CODE and item.is_available
        ]
        if len(matches) != 1:
            return None, (
                f"Spesenart {LUNCH_EXPENSE_CODE} (Mittagessen) ist für Auftrag "
                f"{project_number} in ZERF nicht verfügbar."
            )
        cost_type = matches[0]
        rate = self.gateway.get_expense_rate(day, project.recid, cost_type.key)
        if (rate is None or rate <= 0) and known_rate:
            rate = known_rate
        if rate is None or rate <= 0:
            return None, (
                "ZERF lieferte keinen Ansatz für die Mittagsspesen; bitte die Spese in "
                "ZERF von Hand erfassen."
            )
        return (
            DesiredExpense(
                date=day,
                project_number=normalize_project_number(project.number) or project_number,
                project_recid=project.recid,
                cost_type_key=cost_type.key,
                cost_type_name=cost_type.name,
                quantity=LUNCH_EXPENSE_QUANTITY,
                rate=rate,
            ),
            "",
        )

    def plan(
        self,
        day: str,
        blocks: list[TimeBlock],
        include_lunch_expense: bool,
        *,
        replace: bool,
        remote: list[RemoteExpense] | None = None,
    ) -> tuple[ExpenseAction, ...]:
        """``replace``: ZERF soll danach genau dem Helper entsprechen
        (sonst wird nur ergänzt, nie geändert oder gelöscht)."""
        if not include_lunch_expense:
            # Der Haken wird nicht pro Tag gespeichert (er wird beim Öffnen aus der
            # Fahrtdauer berechnet). Vorhandene Spesen bleiben deshalb ohne Haken
            # immer unverändert; sie müssen dafür nicht einmal gelesen werden.
            return ()
        if remote is None:
            remote = self.gateway.get_expense_day(day)
        lunch = [item for item in remote if is_lunch_expense(item)]
        open_lunch = [item for item in lunch if not is_protected_expense(item)]
        locked_lunch = [item for item in lunch if is_protected_expense(item)]
        actions: list[ExpenseAction] = []

        if not replace and lunch:
            return tuple(
                ExpenseAction("keep", "Mittagsspese ist in ZERF bereits vorhanden.", remote=item)
                for item in lunch
            )

        known_rate = next((item.rate for item in lunch if item.rate > 0), None)
        desired, problem = self.desired_lunch_expense(day, blocks, known_rate)
        if desired is None:
            return (ExpenseAction("conflict", problem),)

        match = next((item for item in lunch if _same(desired, item)), None)
        if match is not None:
            actions.append(
                ExpenseAction("keep", "Gleiche Mittagsspese ist bereits vorhanden.", desired, match)
            )
            rest = [item for item in open_lunch if item.remote_id != match.remote_id]
        elif locked_lunch:
            actions.append(
                ExpenseAction(
                    "locked",
                    "Eine gesperrte Mittagsspese ist bereits vorhanden; sie wird nicht verändert.",
                    desired,
                    locked_lunch[0],
                )
            )
            rest = open_lunch
        elif open_lunch:
            actions.append(
                ExpenseAction(
                    "update", "Vorhandene Mittagsspese wird überschrieben.", desired, open_lunch[0]
                )
            )
            rest = open_lunch[1:]
        else:
            actions.append(ExpenseAction("create", "Mittagsspese wird angelegt.", desired))
            rest = []
        if replace:
            actions += [
                ExpenseAction("delete", "Doppelte Mittagsspese wird gelöscht.", remote=item)
                for item in rest
            ]
        return tuple(actions)

    # ------------------------------------------------------------- Ausführen
    @staticmethod
    def _payload(desired: DesiredExpense, remote: RemoteExpense | None) -> dict[str, Any]:
        return {
            "Recid": remote.remote_id if remote else 0,
            "RevisionCount": remote.revision if remote else 0,
            "Datum": desired.date,
            "Auftrag_Recid": desired.project_recid,
            "Kostenart_Key": desired.cost_type_key,
            "Menge": f"{desired.quantity:.2f}",
            "Faktor": f"{desired.rate:.2f}",
            "Betrag": f"{desired.amount:.2f}",
            "Bemerkungen": LUNCH_EXPENSE_COMMENT,
        }

    def execute(self, day: str, actions: tuple[ExpenseAction, ...]) -> list[ExpenseResult]:
        results: list[ExpenseResult] = []
        for action in actions:
            if not action.is_change:
                continue
            try:
                if action.kind == "delete" and action.remote is not None:
                    current = self.gateway.get_expense(action.remote.remote_id, day)
                    if current.revision != action.remote.revision or is_protected_expense(current):
                        results.append(ExpenseResult(False, "Spese wurde zwischenzeitlich geändert; nicht gelöscht."))
                        continue
                    try:
                        self.gateway.delete_expense(action.remote.remote_id, day)
                    except AmbiguousWriteError:
                        pass  # wird unten durch erneutes Lesen geprüft
                    after = self.gateway.get_expense_day(day)
                    gone = all(item.remote_id != action.remote.remote_id for item in after)
                    results.append(
                        ExpenseResult(gone, "Mittagsspese gelöscht." if gone else "Mittagsspese ist weiterhin vorhanden.")
                    )
                    continue
                desired = action.desired
                if desired is None:
                    continue
                if action.kind == "update" and action.remote is not None:
                    current = self.gateway.get_expense(action.remote.remote_id, day)
                    if current.revision != action.remote.revision or is_protected_expense(current):
                        results.append(ExpenseResult(False, "Spese wurde zwischenzeitlich geändert; nicht überschrieben."))
                        continue
                before_ids = {item.remote_id for item in self.gateway.get_expense_day(day)}
                try:
                    self.gateway.set_expense(self._payload(desired, action.remote))
                except AmbiguousWriteError:
                    pass  # wird unten durch erneutes Lesen geprüft
                after = self.gateway.get_expense_day(day)
                verified = [
                    item
                    for item in after
                    if _same(desired, item)
                    and (
                        item.remote_id == action.remote.remote_id
                        if action.kind == "update" and action.remote
                        else item.remote_id not in before_ids
                    )
                ]
                ok = len(verified) == 1
                results.append(
                    ExpenseResult(
                        ok,
                        f"{action.summary()} {'gespeichert und geprüft' if ok else 'konnte nicht bestätigt werden'}.",
                    )
                )
            except MesserliWebError as exc:
                results.append(ExpenseResult(False, f"Mittagsspesen: {exc}"))
                break
        return results
