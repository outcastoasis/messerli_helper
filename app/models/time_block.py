from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from app.constants import (
    BLOCK_TYPE_BREAK,
    BLOCK_TYPE_COMPENSATION,
    BREAK_COST_TYPE_CODE,
    COMPENSATION_COST_TYPE_CODE,
    GENERAL_WORK_REMARK,
    WORK_COST_TYPE_LABELS,
    WORK_COST_TYPES,
)
from app.utils.time_utils import parse_time_text


@dataclass(slots=True)
class TimeBlock:
    id: str = field(default_factory=lambda: str(uuid4()))
    date: str = ""
    start_time: str = ""
    end_time: str = ""
    block_type: str = "work"
    project_number: str = ""
    cost_type_code: str = ""
    comment: str = ""
    legacy_remark: str = ""
    # Kept as a source-compatible facade for existing UI code and old JSON files.
    remark: str = ""
    custom_remark: str = ""
    # Outlook-Termin, aus dem der Block angelegt wurde (verhindert Doppelte).
    calendar_id: str = ""

    def __post_init__(self) -> None:
        if (
            self.block_type == BLOCK_TYPE_COMPENSATION
            and self.cost_type_code.strip().casefold() == "k"
        ):
            # Older helper files used the local alias K. ZERF exposes K-ÜS.
            self.cost_type_code = COMPENSATION_COST_TYPE_CODE
        selected_label = self.legacy_remark or self.remark
        if not self.legacy_remark:
            self.legacy_remark = selected_label
        if not self.remark:
            self.remark = selected_label or WORK_COST_TYPE_LABELS.get(
                self.cost_type_code, ""
            )
        if not self.cost_type_code:
            if self.block_type == BLOCK_TYPE_BREAK:
                self.cost_type_code = BREAK_COST_TYPE_CODE
            elif self.block_type == BLOCK_TYPE_COMPENSATION:
                self.cost_type_code = COMPENSATION_COST_TYPE_CODE
            else:
                self.cost_type_code = WORK_COST_TYPES.get(selected_label, "")
        if not self.comment:
            if self.cost_type_code == WORK_COST_TYPES.get(GENERAL_WORK_REMARK):
                self.comment = self.custom_remark.strip()
            elif selected_label:
                self.comment = selected_label
        if self.cost_type_code == WORK_COST_TYPES.get(GENERAL_WORK_REMARK):
            if not self.custom_remark:
                self.custom_remark = self.comment

    @property
    def cost_type_label(self) -> str:
        return (
            self.remark
            or self.legacy_remark
            or WORK_COST_TYPE_LABELS.get(self.cost_type_code, self.cost_type_code)
        )

    @property
    def effective_comment(self) -> str:
        return self.comment.strip()

    @property
    def start_minutes(self) -> int:
        return parse_time_text(self.start_time)

    @property
    def end_minutes(self) -> int:
        return parse_time_text(self.end_time)

    @property
    def duration_minutes(self) -> int:
        return self.end_minutes - self.start_minutes

    @property
    def is_break(self) -> bool:
        return self.block_type == BLOCK_TYPE_BREAK

    @property
    def is_compensation(self) -> bool:
        return self.block_type == BLOCK_TYPE_COMPENSATION

    @property
    def is_productive(self) -> bool:
        return not self.is_break

    def display_project(self) -> str:
        if self.is_break:
            return "Pause"
        if self.is_compensation:
            return "Kompensation"
        return self.project_number

    def sort_key(self) -> tuple[str, int, int, str]:
        return (self.date, self.start_minutes, self.end_minutes, self.id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "date": self.date,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "block_type": self.block_type,
            "project_number": self.project_number,
            "cost_type_code": self.cost_type_code,
            "comment": self.comment,
            "legacy_remark": self.legacy_remark or self.remark,
            "remark": self.remark,
            "custom_remark": self.custom_remark,
            "calendar_id": self.calendar_id,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "TimeBlock":
        return cls(
            id=str(payload.get("id") or uuid4()),
            date=str(payload.get("date", "")),
            start_time=str(payload.get("start_time", "")),
            end_time=str(payload.get("end_time", "")),
            block_type=str(payload.get("block_type", "work")),
            project_number=str(payload.get("project_number", "")),
            cost_type_code=str(payload.get("cost_type_code", "")),
            comment=str(payload.get("comment", "")),
            legacy_remark=str(payload.get("legacy_remark", "")),
            remark=str(payload.get("remark", "")),
            custom_remark=str(payload.get("custom_remark", "")),
            calendar_id=str(payload.get("calendar_id", "") or ""),
        )
