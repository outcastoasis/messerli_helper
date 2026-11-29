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
    background_sync_enabled: bool = False
    background_sync_days: list[str] = field(default_factory=list)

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
            "background_sync_enabled": self.background_sync_enabled,
            "background_sync_days": sorted(set(self.background_sync_days)),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "AppPreferences":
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
            background_sync_enabled=bool(
                payload.get("background_sync_enabled", False)
            ),
            background_sync_days=_valid_background_days(
                payload.get("background_sync_days", [])
            ),
        )


def _valid_background_days(value: Any) -> list[str]:
    """Keep only unique ISO dates from potentially older preference files."""
    from datetime import date

    if not isinstance(value, (list, tuple, set)):
        return []
    days: set[str] = set()
    for item in value:
        text = str(item).strip()
        try:
            parsed = date.fromisoformat(text)
        except ValueError:
            continue
        if parsed.isoformat() == text:
            days.add(text)
    return sorted(days)
