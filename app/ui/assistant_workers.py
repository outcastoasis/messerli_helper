from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Signal

from app.services.calendar_service import CalendarError, CalendarService
from app.services.pc_activity_service import PcActivity, PcActivityService


class PcActivityWorker(QThread):
    """Liest die PC-Ein-/Ausschaltzeiten eines Tages (nur lesend)."""

    completed = Signal(object)

    def __init__(self, data_dir: Path, day: str, parent=None) -> None:
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self.day = day

    def run(self) -> None:
        try:
            activity = PcActivityService(self.data_dir).load(self.day)
        except Exception:
            activity = PcActivity(self.day)
        self.completed.emit(activity)


class CalendarLoadWorker(QThread):
    """Liest die Outlook-Termine eines Tages (nur lesend)."""

    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, day: str, mailbox: str = "", parent=None) -> None:
        super().__init__(parent)
        self.day = day
        self.mailbox = mailbox

    def run(self) -> None:
        try:
            self.completed.emit(CalendarService().load_day(self.day, self.mailbox))
        except CalendarError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(f"Der Outlook-Kalender konnte nicht gelesen werden: {exc}")
