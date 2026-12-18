from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.constants import (
    CERTIFICATE_MODE_AUTOMATIC,
    DEFAULT_CERTIFICATE_FINGERPRINT,
    DEFAULT_COUNTDOWN_SECONDS,
    DEFAULT_TYPING_INTERVAL,
    DEFAULT_WEB_BASE_URL,
    TRANSFER_MODE_KEYBOARD,
)


@dataclass(slots=True)
class AppPreferences:
    last_project_number: str = ""
    last_work_remark: str = ""
    countdown_seconds: int = DEFAULT_COUNTDOWN_SECONDS
    typing_interval: float = DEFAULT_TYPING_INTERVAL
    project_badge_assignments: dict[str, int] = field(default_factory=dict)
    skipped_update_version: str = ""
    tutorial_completed: bool = False
    feature_tutorial_seen_version: str = ""
    web_base_url: str = DEFAULT_WEB_BASE_URL
    web_username: str = ""
    transfer_mode: str = TRANSFER_MODE_KEYBOARD
    certificate_mode: str = CERTIFICATE_MODE_AUTOMATIC
    certificate_fingerprint: str = DEFAULT_CERTIFICATE_FINGERPRINT
    # Ansicht
    show_pc_markers: bool = True
    show_calendar_button: bool = True
    show_web_tile: bool = True
    # Kalender (Outlook)
    calendar_mailbox: str = ""
    calendar_include_all_day: bool = False
    calendar_include_free: bool = False
    calendar_hide_private_titles: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "last_project_number": self.last_project_number,
            "last_work_remark": self.last_work_remark,
            "countdown_seconds": self.countdown_seconds,
            "typing_interval": self.typing_interval,
            "project_badge_assignments": self.project_badge_assignments,
            "skipped_update_version": self.skipped_update_version,
            "tutorial_completed": self.tutorial_completed,
            "feature_tutorial_seen_version": self.feature_tutorial_seen_version,
            "web_base_url": self.web_base_url,
            "web_username": self.web_username,
            "transfer_mode": self.transfer_mode,
            "certificate_mode": self.certificate_mode,
            "certificate_fingerprint": self.certificate_fingerprint,
            "show_pc_markers": self.show_pc_markers,
            "show_calendar_button": self.show_calendar_button,
            "show_web_tile": self.show_web_tile,
            "calendar_mailbox": self.calendar_mailbox,
            "calendar_include_all_day": self.calendar_include_all_day,
            "calendar_include_free": self.calendar_include_free,
            "calendar_hide_private_titles": self.calendar_hide_private_titles,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "AppPreferences":
        # Felder älterer Versionen (z.B. der entfernte Hintergrundbetrieb)
        # werden beim Laden ignoriert.
        raw_assignments = payload.get("project_badge_assignments", {})
        assignments: dict[str, int] = {}
        if isinstance(raw_assignments, dict):
            for project_number, color_index in raw_assignments.items():
                try:
                    assignments[str(project_number)] = int(color_index)
                except (TypeError, ValueError):
                    continue
        return cls(
            last_project_number=str(payload.get("last_project_number", "")),
            last_work_remark=str(payload.get("last_work_remark", "")),
            countdown_seconds=int(
                payload.get("countdown_seconds", DEFAULT_COUNTDOWN_SECONDS)
            ),
            typing_interval=float(payload.get("typing_interval", DEFAULT_TYPING_INTERVAL)),
            project_badge_assignments=assignments,
            skipped_update_version=str(payload.get("skipped_update_version", "")),
            tutorial_completed=bool(payload.get("tutorial_completed", False)),
            feature_tutorial_seen_version=str(
                payload.get("feature_tutorial_seen_version", "")
            ),
            web_base_url=str(payload.get("web_base_url", DEFAULT_WEB_BASE_URL)),
            web_username=str(payload.get("web_username", "")),
            transfer_mode=str(payload.get("transfer_mode", TRANSFER_MODE_KEYBOARD)),
            certificate_mode=str(
                payload.get("certificate_mode", CERTIFICATE_MODE_AUTOMATIC)
            ),
            certificate_fingerprint=str(
                payload.get(
                    "certificate_fingerprint", DEFAULT_CERTIFICATE_FINGERPRINT
                )
            ),
            show_pc_markers=bool(payload.get("show_pc_markers", True)),
            show_calendar_button=bool(payload.get("show_calendar_button", True)),
            show_web_tile=bool(payload.get("show_web_tile", True)),
            calendar_mailbox=str(payload.get("calendar_mailbox", "") or ""),
            calendar_include_all_day=bool(payload.get("calendar_include_all_day", False)),
            calendar_include_free=bool(payload.get("calendar_include_free", False)),
            calendar_hide_private_titles=bool(
                payload.get("calendar_hide_private_titles", True)
            ),
        )
