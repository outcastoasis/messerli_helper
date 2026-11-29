import json

import pytest

from app.automation.sequence import build_steps_for_block
from app.constants import COMPENSATION_COST_TYPE_CODE, WORK_COST_TYPES
from app.models.time_block import TimeBlock
from app.storage.json_store import JsonStorage
from app.utils.time_utils import format_messerli_time, parse_messerli_time


def test_all_rts_cost_types_are_available() -> None:
    assert {f"30.{number:02d}" for number in range(1, 14)} <= set(
        WORK_COST_TYPES.values()
    )
    assert WORK_COST_TYPES["Ing. Detailplanung"] == "30.05"
    assert WORK_COST_TYPES["Ing. Programmierung"] == "30.06"
    assert WORK_COST_TYPES["Ing. IBN"] == "30.07"


def test_old_day_json_is_migrated_without_manual_change(tmp_path) -> None:
    storage = JsonStorage(tmp_path)
    old_payload = {
        "date": "2026-09-07",
        "blocks": [
            {
                "id": "old-admin",
                "date": "2026-09-07",
                "start_time": "08:00",
                "end_time": "09:00",
                "block_type": "work",
                "project_number": "12345",
                "remark": "Admin",
                "custom_remark": "",
            },
            {
                "id": "old-general",
                "date": "2026-09-07",
                "start_time": "09:00",
                "end_time": "10:00",
                "block_type": "work",
                "project_number": "12345",
                "remark": "10: Allgemein",
                "custom_remark": "Abklärung Kunde",
            },
        ],
    }
    (tmp_path / "days" / "2026-09-07.json").write_text(
        json.dumps(old_payload), encoding="utf-8"
    )

    blocks = storage.load_day("2026-09-07")

    assert blocks[0].cost_type_code == "30.01"
    assert blocks[0].comment == "Admin"
    assert blocks[1].cost_type_code == "10"
    assert blocks[1].comment == "Abklärung Kunde"

    storage.save_day("2026-09-07", blocks)
    saved = json.loads(
        (tmp_path / "days" / "2026-09-07.json").read_text(encoding="utf-8")
    )
    assert saved["schema_version"] == 2
    assert saved["blocks"][0]["cost_type_code"] == "30.01"


def test_old_compensation_alias_is_migrated_to_visible_zerf_code() -> None:
    block = TimeBlock(
        date="2026-09-07",
        start_time="17:00",
        end_time="18:00",
        block_type="compensation",
        cost_type_code="K",
    )
    assert block.cost_type_code == COMPENSATION_COST_TYPE_CODE == "K-ÜS"


def test_keyboard_fallback_uses_separate_cost_type_and_comment() -> None:
    block = TimeBlock(
        date="2026-09-07",
        start_time="08:00",
        end_time="09:00",
        project_number="12345",
        cost_type_code="30.06",
        comment="Schnittstelle programmieren",
        remark="Ing. Programmierung",
    )
    writes = [step.value for step in build_steps_for_block(block) if step.action == "write"]
    assert writes == ["12345", "30.06", "Schnittstelle programmieren", "08.00", "09.00"]


@pytest.mark.parametrize(
    ("local", "remote"),
    [("08:00", "08.00"), ("08:15", "08.25"), ("08:30", "08.50"), ("08:45", "08.75")],
)
def test_zerf_time_format_roundtrip(local: str, remote: str) -> None:
    assert format_messerli_time(local) == remote
    assert parse_messerli_time(remote) == local


def test_unknown_zerf_minutes_are_rejected() -> None:
    with pytest.raises(ValueError, match="Unbekannte ZERF-Minuten"):
        parse_messerli_time("08.20")
