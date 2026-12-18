from __future__ import annotations

from dataclasses import replace

from PySide6.QtWidgets import QApplication

from app.integrations.messerli_web.mapper import map_expense
from app.integrations.messerli_web.models import (
    ConnectionStatus,
    RemoteCostType,
    RemoteDayContext,
    RemoteExpense,
    RemoteProject,
    SetTimeResult,
)
from app.models.time_block import TimeBlock
from app.services.day_replace_service import DayReplaceService
from app.services.expense_service import ExpenseService, lunch_expense_project
from app.services.sync_service import SyncService
from app.services.sync_state_service import SyncStateService
from app.ui.replace_dialog import ReplaceConfirmationDialog

DAY = "2026-11-12"

# Echte, von Hand in ZERF erfasste Mittagsspese (Diagnose vom 13.11.2026).
REAL_GETSPESEN = {
    "Recid": 14561, "RevisionCount": 1, "Auftrag_Recid": 8034,
    "Auftrag_Name": "25308: Neubau Naturhistorisches Museum Basel",
    "Kostenart_Key": "2_114", "Kostenart_Name": "52 : Mittagessen (REB)",
    "Datum": "/Date(1794438000000+0100)/", "Menge": 1.0, "Betrag": 16.0, "Faktor": 16.0,
    "Bemerkungen": "Mittag", "ZerfStatus": "offen", "Gesperrt": False,
    "KostenartInfo": {"Ansatz": 16.0, "Einheit": "Fr.", "AnsatzUeberschreibbar": True},
}


class FakeGateway:
    def __init__(self, expenses=None, *, rate=16.0, lunch_available=True) -> None:
        self.entries = []
        self.expenses: list[RemoteExpense] = list(expenses or [])
        self.rate = rate
        self.lunch_available = lunch_available
        self.expense_posts: list[dict] = []
        self.expense_deletes: list[int] = []
        self.projects = {"25308": RemoteProject(8034, "25308", "Neubau"), "25325": RemoteProject(9, "25325", "X")}

    # Zeiten (minimal)
    def login(self, u, p):
        return ConnectionStatus(True, "strict", True, True, u)

    def get_day(self, day):
        return []

    def get_day_context(self, day):
        return RemoteDayContext(
            day, tuple(self.projects.values()),
            (RemoteCostType("k-30-02", "30.02", "30.02 : Projektleitung"),
             RemoteCostType("k-p", "P", "P : Pause")), 2, 2,
        )

    def resolve_project(self, day, number):
        return self.projects[number]

    def get_cost_types(self, day, recid):
        return list(self.get_day_context(day).cost_types)

    def set_time(self, payload):
        return SetTimeResult(1, 1)

    # Spesen
    def get_expense_day(self, day):
        return [item for item in self.expenses if item.date == day]

    def get_expense(self, remote_id, day=""):
        return next(item for item in self.expenses if item.remote_id == remote_id)

    def get_expense_cost_types(self, day, recid):
        types = [RemoteCostType("2_28", "51", "51 : Frühstück (REB)")]
        if self.lunch_available:
            types.append(RemoteCostType("2_114", "52", "52 : Mittagessen (REB)"))
        return types, {}

    def get_expense_rate(self, day, recid, key):
        return self.rate

    def set_expense(self, payload):
        self.expense_posts.append(payload)
        recid = payload["Recid"] or 20000 + len(self.expense_posts)
        project = next(p for p in self.projects.values() if p.recid == payload["Auftrag_Recid"])
        expense = RemoteExpense(
            recid, (payload["RevisionCount"] or 0) + 1, payload["Datum"], project.recid,
            project.number, payload["Kostenart_Key"], "52" if payload["Kostenart_Key"] == "2_114" else "51",
            float(payload["Menge"]), float(payload["Faktor"]), float(payload["Betrag"]),
            payload["Bemerkungen"], "offen",
        )
        self.expenses = [item for item in self.expenses if item.remote_id != recid] + [expense]
        return recid

    def delete_expense(self, remote_id, day):
        self.expense_deletes.append(remote_id)
        self.expenses = [item for item in self.expenses if item.remote_id != remote_id]


def blocks_like_12_11() -> list[TimeBlock]:
    def work(start, end, project, remark, code):
        return TimeBlock(date=DAY, start_time=start, end_time=end, project_number=project,
                         cost_type_code=code, remark=remark, comment=remark)

    return [
        work("08:30", "10:00", "25308", "Projektleitung", "30.02"),
        work("10:00", "11:15", "25308", "Fahrt", "30.04"),
        work("11:15", "12:00", "25308", "Projektleitung", "30.02"),
        TimeBlock(date=DAY, start_time="12:00", end_time="13:00", block_type="break", remark="Mittag"),
        work("13:00", "17:00", "25308", "Projektleitung", "30.02"),
        work("17:00", "18:15", "25308", "Fahrt", "30.04"),
        work("18:15", "18:45", "25325", "Projektleitung", "30.02"),
    ]


def real_expense() -> RemoteExpense:
    return map_expense(REAL_GETSPESEN, DAY)


def test_real_zerf_expense_is_mapped() -> None:
    expense = real_expense()
    assert (expense.project_recid, expense.project_number) == (8034, "25308")
    assert (expense.cost_type_key, expense.cost_type_code) == ("2_114", "52")
    assert (expense.quantity, expense.rate, expense.amount) == (1.0, 16.0, 16.0)
    assert expense.comment == "Mittag" and not expense.locked


def test_project_is_taken_from_longest_drive_else_before_lunch() -> None:
    assert lunch_expense_project(blocks_like_12_11()) == "25308"
    without_drive = [b for b in blocks_like_12_11() if b.remark != "Fahrt"]
    assert lunch_expense_project(without_drive) == "25308"


def test_create_payload_matches_hand_made_zerf_expense() -> None:
    gateway = FakeGateway()
    service = ExpenseService(gateway)
    actions = service.plan(DAY, blocks_like_12_11(), True, replace=True)
    assert [a.kind for a in actions] == ["create"]

    results = service.execute(DAY, actions)

    assert all(r.success for r in results)
    assert gateway.expense_posts == [{
        "Recid": 0, "RevisionCount": 0, "Datum": DAY, "Auftrag_Recid": 8034,
        "Kostenart_Key": "2_114", "Menge": "1.00", "Faktor": "16.00", "Betrag": "16.00",
        "Bemerkungen": "Mittag",
    }]


def test_existing_identical_expense_is_kept() -> None:
    gateway = FakeGateway([real_expense()])
    actions = ExpenseService(gateway).plan(DAY, blocks_like_12_11(), True, replace=True)
    assert [a.kind for a in actions] == ["keep"]


def test_replace_updates_wrong_expense_and_deletes_duplicates_but_not_other_types() -> None:
    wrong = replace(real_expense(), project_recid=9, project_number="25325")
    duplicate = replace(real_expense(), remote_id=14562, project_recid=9, project_number="25325")
    breakfast = replace(real_expense(), remote_id=14563, cost_type_key="2_28", cost_type_code="51")
    gateway = FakeGateway([wrong, duplicate, breakfast])
    service = ExpenseService(gateway)

    actions = service.plan(DAY, blocks_like_12_11(), True, replace=True)
    assert [(a.kind, a.remote.remote_id if a.remote else None) for a in actions] == [
        ("update", 14561), ("delete", 14562)
    ]
    results = service.execute(DAY, actions)
    assert all(r.success for r in results), results
    remaining = {(e.remote_id, e.cost_type_code, e.project_number) for e in gateway.expenses}
    assert remaining == {(14561, "52", "25308"), (14563, "51", "25308")}


def test_without_checkbox_existing_expense_is_never_deleted() -> None:
    gateway = FakeGateway([real_expense()])
    actions = ExpenseService(gateway).plan(DAY, blocks_like_12_11(), False, replace=True)
    assert actions == ()
    assert gateway.expense_deletes == []


def test_add_mode_never_changes_existing_expense() -> None:
    gateway = FakeGateway([replace(real_expense(), amount=20.0)])
    actions = ExpenseService(gateway).plan(DAY, blocks_like_12_11(), True, replace=False)
    assert [a.kind for a in actions] == ["keep"]


def test_locked_expense_is_not_touched() -> None:
    gateway = FakeGateway([replace(real_expense(), amount=20.0, locked=True)])
    actions = ExpenseService(gateway).plan(DAY, blocks_like_12_11(), True, replace=True)
    assert [a.kind for a in actions] == ["locked"]


def test_missing_cost_type_or_rate_is_a_clear_conflict() -> None:
    no_type = ExpenseService(FakeGateway(lunch_available=False)).plan(
        DAY, blocks_like_12_11(), True, replace=True
    )
    assert no_type[0].kind == "conflict" and "nicht verfügbar" in no_type[0].reason
    no_rate = ExpenseService(FakeGateway(rate=None)).plan(DAY, blocks_like_12_11(), True, replace=True)
    assert no_rate[0].kind == "conflict" and "Ansatz" in no_rate[0].reason
    # Fallback: Ansatz einer vorhandenen Mittagsspese
    fallback = ExpenseService(
        FakeGateway([replace(real_expense(), project_recid=9, project_number="25325")], rate=None)
    ).plan(DAY, blocks_like_12_11(), True, replace=True)
    assert fallback[0].kind == "update" and fallback[0].desired.rate == 16.0


def test_replace_day_writes_lunch_expense_after_time_entries(tmp_path) -> None:
    gateway = FakeGateway()
    service = DayReplaceService(SyncService(gateway, SyncStateService(tmp_path)), tmp_path / "b")
    preview = service.preview(DAY, [], include_lunch_expense=True)
    # Ohne Arbeitsblöcke gibt es kein Projekt -> Konflikt, aber kein Absturz.
    assert preview.expense_actions[0].kind == "conflict"

    gateway = FakeGateway()
    blocks = blocks_like_12_11()
    service = DayReplaceService(SyncService(gateway, SyncStateService(tmp_path)), tmp_path / "b")
    preview = service.preview(DAY, blocks, include_lunch_expense=True)
    assert [a.kind for a in preview.expense_actions] == ["create"]
    assert preview.has_changes


def test_replace_dialog_shows_expense_row() -> None:
    QApplication.instance() or QApplication([])
    gateway = FakeGateway()
    service = DayReplaceService(SyncService(gateway, SyncStateService(".")), ".")
    preview = service.preview(DAY, [], include_lunch_expense=False)
    preview = replace(
        preview,
        expense_actions=ExpenseService(gateway).plan(DAY, blocks_like_12_11(), True, replace=True),
    )
    dialog = ReplaceConfirmationDialog(preview)
    last = dialog.table.rowCount() - 1
    assert dialog.table.item(last, 0).text() == "Wird angelegt"
    assert dialog.table.item(last, 1).text() == "Spese"
    assert dialog.table.item(last, 2).text() == "25308"
    assert dialog.table.item(last, 5).text().startswith("16.00 Fr.")
